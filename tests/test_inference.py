"""Exercise task parsing, program discovery and tool boundaries without model calls."""

import json
import shutil
from pathlib import Path

import pytest

from reelvolve.config import Config
from reelvolve.data.dataset import Example
from reelvolve.data.task import Task
from reelvolve.inference.handoff import HandoffError, read_text
from reelvolve.inference.renderer import RenderError, snapshot
from reelvolve.inference.request import RequestInvalid
from reelvolve.inference.video import VideoSession
from reelvolve.models.llm.client import Client
from reelvolve.models.video import Request
from reelvolve.runtime.workspace import prepare_scene, program_hash

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/001/task.json"


def test_example_from_another_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    example = Example.load(EXAMPLE, EXAMPLE.with_name("rubric.json"))
    assert example.name == EXAMPLE.parent.name
    task = example.task
    assert len(task.references) == 3
    assert task.settings() == {"width": 960, "height": 544, "fps": 24, "frames": 360}
    payload = prepare_scene(task, ROOT / "programs/f0", tmp_path)
    assert len(payload["reference_images_jpeg"]) == len(task.references)
    assert all((tmp_path / image).is_file() for image in payload["reference_images_jpeg"])
    assert (tmp_path / "vendor/three.module.js").is_file()
    assert "id" not in payload


@pytest.mark.parametrize("duration", [True, 4, 5.5, 16])
def test_invalid_duration(duration):
    with pytest.raises(ValueError):
        Task("A swinging bell", duration, "16:9")


def test_external_program_identity(tmp_path):
    program = ROOT / "programs/f0"
    copy = tmp_path / "custom"
    shutil.copytree(program, copy)
    assert program_hash(copy) == program_hash(program)
    (copy / "f_code/lib").mkdir()
    (copy / "f_code/lib/tool.js").write_text("export const size = 1")
    assert program_hash(copy) != program_hash(program)
    (copy / "link").symlink_to(EXAMPLE)
    with pytest.raises(ValueError):
        program_hash(copy)


def test_read_paths_stay_in_workspace(tmp_path):
    work = tmp_path / "work"
    (work / "case").mkdir(parents=True)
    (work / "case/index.html").symlink_to(EXAMPLE)
    (work / "handoff.txt").symlink_to(EXAMPLE)
    with pytest.raises(RenderError):
        snapshot(work, tmp_path / "store")
    with pytest.raises(HandoffError):
        read_text(work)
    assert read_text(work, closing=True) is None


def planning_session(tmp_path, *, require_pair=False):
    cfg = Config()
    return VideoSession(
        Task.load(EXAMPLE),
        {},
        tmp_path,
        Client(cfg.llm, cfg.plan_limits),
        "f_video",
        60,
        require_pair=require_pair,
    )


def test_attachment_validation_and_single_submission(tmp_path):
    session = planning_session(tmp_path)

    def submit(text, images):
        return session.call("submit", {"text": text, "use_proxy": False, "images": images})

    assert not submit("Look at [@Image1]", [])["ok"]
    assert not submit("Look at [@Image2]", [1])["ok"]
    assert not submit("Duplicate", [1, 1])["ok"]
    assert not submit("No proxy [@Video1]", [])["ok"]
    assert not session.call("render_video", {})["ok"]
    assert submit("Match [@Image1]", [1])["finish"]
    assert not submit("Replace request", [])["ok"]
    session.call("fallback", {})
    assert json.loads(session.plan_path.read_text())["text"] == "Match [@Image1]"


def test_last_admitted_request_can_deliver(tmp_path):
    session = planning_session(tmp_path)
    session.gateway.requests = session.gateway.limits.max_requests
    assert session.call("submit", {"text": "A quiet clock", "images": [], "use_proxy": False})["ok"]
    assert session.stage_status()["reason"] == "submitted"


def test_fallback_preserves_reference_order(tmp_path):
    session = planning_session(tmp_path)
    assert session.call("fallback", {})["ok"]
    data = json.loads(session.plan_path.read_text())
    assert data["kind"] == "fallback" and data["images"] == [1, 2, 3] and not data["use_proxy"]


def test_cvm_rejects_incomplete_inputs(tmp_path):
    session = planning_session(tmp_path, require_pair=True)
    assert not session.call("submit", {"text": "A bell", "use_proxy": False, "images": [1]})["ok"]
    assert not session.call("fallback", {})["ok"]
    assert not session.plan_path.exists()


def test_saved_request_cannot_attach_external_files(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (tmp_path / "private.txt").write_text("private")
    path = root / "request.json"
    path.write_text(
        json.dumps(
            {
                "prompt": "A bell",
                "duration_seconds": 5,
                "aspect_ratio": "16:9",
                "proxy": None,
                "images": ["../private.txt"],
            }
        )
    )
    with pytest.raises(RequestInvalid):
        Request.load(path)
