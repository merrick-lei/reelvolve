"""Run both policy stages with the same scene and conditioning contracts."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from reelvolve.config import Config
from reelvolve.data.task import Task
from reelvolve.models.llm.client import Client
from reelvolve.runtime.sandbox import check_sandbox
from reelvolve.runtime.worker import run_stage
from reelvolve.runtime.workspace import (
    prepare_scene,
    program_hash,
    reference_inputs,
    write_json,
)

from . import renderer
from .instructions import spec_text, video_spec_text
from .scene import SceneSession
from .tools.session import uniform_times
from .video import VideoSession

LOG = logging.getLogger(__name__)


def _run_scene(task, program, config, folder, output):
    work = folder / "workspace"
    payload = prepare_scene(task, program, work)
    limits = config.scene_limits
    scene = SceneSession(
        task, work, folder / "records", Client(config.llm, limits), "f_code", limits.minutes * 60
    )
    spec = spec_text(task)
    if config.video.backend == "seedance":
        spec += "\nThe final video model is Seedance. Any mention of H3 in the program refers to the final video stage."
    info = run_stage(scene, program, work, payload, spec)
    delivery = scene.closing()
    info.update(delivery=delivery["delivery"], drafts=len(scene.state["drafts"]))
    if delivery["draft"]:
        draft = Path(delivery["draft"]["dir"])
        for name in ("proxy.mp4", "camera_trajectory.json"):
            shutil.copyfile(draft / name, output / name)
        info["render"] = json.loads((draft / "render.json").read_text())
        source = Path(delivery["draft"]["snapshot_dir"])
        shutil.copytree(source / "case", output / "scene")
    else:
        LOG.warning("The scene stage produced no complete draft.")
    if delivery["handoff_text"]:
        (output / "handoff.txt").write_text(delivery["handoff_text"], encoding="utf-8")
    return info, delivery


def _prepare_artifact(task, delivery, work, output):
    settings = task.settings()
    artifact = {
        "delivery": delivery["delivery"],
        "settings": settings,
        "handoff_text": delivery["handoff_text"],
        "proxy": None,
        "source": None,
        "proxy_sheet": None,
    }
    if delivery["draft"]:
        video = output / "proxy.mp4"
        times = uniform_times(task.frames, settings["fps"], 12)
        indices = [renderer.frame_of(t, settings["fps"], task.frames) for t in times]
        sheet = renderer.contact_sheet(
            renderer.video_frames(video, indices), [f"{t:.3f} s" for t in times]
        )
        (work / "proxy_sheet.jpg").write_bytes(sheet)
        (output / "preview.jpg").write_bytes(sheet)
        source = Path(delivery["draft"]["snapshot_dir"])
        shutil.copytree(source, work / "proxy" / "source")
        shutil.copyfile(video, work / "proxy" / "proxy.mp4")
        artifact.update(proxy=str(video), source=str(source), proxy_sheet="proxy_sheet.jpg")
    return artifact


def _run_plan(task, program, config, folder, output, delivery):
    work = folder / "workspace"
    payload = reference_inputs(task, work)
    limits = config.plan_limits
    artifact = _prepare_artifact(task, delivery, work, output)
    video = VideoSession(
        task,
        artifact,
        folder / "records",
        Client(config.llm, limits),
        "f_video",
        limits.minutes * 60,
        require_pair=config.video.uses_cvm,
    )
    payload["artifact"] = {k: v for k, v in artifact.items() if k not in {"proxy", "source"}}
    payload["char_budget"] = video.char_budget()
    spec = video_spec_text(task, config.video.resolution)
    if config.video.backend == "seedance":
        spec = spec.replace("H3 request", "Seedance request")
        spec += (
            "\nThe video model is Seedance. Any mention of H3 in the program denotes this video stage."
            " Describe a new video using the selected references for staging, motion and appearance."
            " Avoid commands to edit or extend an existing clip."
            " Use [@Image1], [@Image2] and [@Video1] as applicable. The backend translates these labels."
        )
    if config.video.uses_cvm:
        spec += "\nThis backend requires the proxy as [@Video1] and exactly one reference image as [@Image1]."
    info = run_stage(video, program, work, payload, spec)
    if not video.plan_path.exists():
        raise RuntimeError("The request stage did not produce a valid plan.")
    plan = json.loads(video.plan_path.read_text(encoding="utf-8"))
    if plan["kind"] == "fallback":
        LOG.warning("The program chose the fallback request with the original prompt and no proxy.")
    attachments = []
    for i, number in enumerate(plan["images"], 1):
        image = task.references[number - 1]
        relative = f"images/{i:02d}{image.suffix.lower()}"
        (output / "images").mkdir(exist_ok=True)
        shutil.copyfile(image, output / relative)
        attachments.append(relative)
    request = {
        "prompt": plan["text"],
        "duration_seconds": task.duration,
        "aspect_ratio": task.ratio,
        "proxy": "proxy.mp4" if plan["use_proxy"] else None,
        "images": attachments,
    }
    write_json(output / "request.json", request)
    return {
        **info,
        "kind": plan["kind"],
        "references": plan["images"],
        "use_proxy": plan["use_proxy"],
    }


def run(task: Task, program: Path, config: Config, output: Path, *, stop_after: str = "video"):
    """Create an output directory. A complete request can be submitted separately."""
    if stop_after not in {"scene", "plan", "video"}:
        raise ValueError("Choose scene, plan or video.")
    if stop_after != "scene":
        config.video.check_inputs(task.duration, task.ratio, task.references)
    config.llm.check()
    if stop_after == "video":
        config.video.check()
    check_sandbox()
    program = program.resolve(strict=True)
    fingerprint = program_hash(program)
    output = output.resolve()
    if output.is_relative_to(program):
        raise ValueError("Choose an output directory outside the program.")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    summary = {"program_sha256": fingerprint, "settings": task.settings()}
    with TemporaryDirectory(prefix="reelvolve-") as tmp:
        root = Path(tmp).resolve()
        frozen = root / "program"
        shutil.copytree(program, frozen, ignore=shutil.ignore_patterns("__pycache__"))
        if program_hash(frozen) != fingerprint:
            raise RuntimeError("The program changed while preparing the run.")
        LOG.info("Building the scene")
        summary["scene"], delivery = _run_scene(task, frozen, config, root / "scene", output)
        write_json(output / "result.json", summary)
        if stop_after == "scene":
            return summary
        if config.video.uses_cvm and delivery["draft"] is None:
            raise RuntimeError("CVM requires a scene proxy. The scene stage returned no draft.")
        LOG.info("Planning the generation request")
        summary["plan"] = _run_plan(task, frozen, config, root / "plan", output, delivery)
        write_json(output / "result.json", summary)
    if stop_after == "video":
        from reelvolve.models.video import generate

        LOG.info("Generating the final video")
        task_id = generate(output / "request.json", config.video, output / "final.mp4")
        summary["video"] = {"backend": config.video.backend, "file": "final.mp4"}
        if task_id:
            summary["video"].update(model=config.video.model, task_id=task_id)
        write_json(output / "result.json", summary)
    return summary
