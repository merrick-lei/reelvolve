"""Check video concurrency and recovery without contacting a model."""

from contextlib import nullcontext
from pathlib import Path
from threading import Barrier, Lock
from time import sleep

import httpx
import pytest

from reelvolve.config import Config, VideoModel
from reelvolve.evolution import runs
from reelvolve.models.video import Request, http

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "programs/f0"


def save_plan(folder):
    folder.mkdir(parents=True)
    (folder / "request.json").write_text("{}")
    (folder / "result.json").write_text("{}")


@pytest.mark.parametrize(
    "preset,serial",
    [("h3", True), ("h3-local", True), ("minimax", False), ("seedance", False), ("http", False)],
)
def test_only_self_hosted_generation_is_serial(
    tmp_path, sample_example, monkeypatch, preset, serial
):
    config = Config.load(ROOT / f"configs/{preset}.yaml")
    config.evolution.workers = 2
    gpu = Lock()
    planning, generation, judging = (Barrier(2, timeout=5) for _ in range(3))

    def plan(task, program, settings, folder, **kwargs):
        save_plan(folder)
        planning.wait()

    def generate(request, video, output):
        if serial:
            assert gpu.acquire(blocking=False), "Two jobs reached the same GPU"
            try:
                sleep(0.05)
            finally:
                gpu.release()
        else:
            generation.wait()
        output.touch()

    def evaluate(*args):
        judging.wait()
        return {}

    monkeypatch.setattr(runs, "run", plan)
    monkeypatch.setattr(runs, "generate", generate)
    monkeypatch.setattr(runs, "evaluate", evaluate)
    runner = runs.Runner(tmp_path, config, 2)
    jobs = runner.batch([sample_example], PROGRAM, tmp_path / "batch", repeats=2)
    assert len(jobs) == 2
    assert all((take[0].production / "final.mp4").is_file() for take in jobs)


@pytest.mark.parametrize(
    "profile,status,message,retryable",
    [
        ("cvm", 409, "The GPU is busy.", True),
        ("cvm", 409, "Already submitted", False),
        ("cvm", 500, "The GPU is busy.", False),
        ("general", 409, "The GPU is busy.", False),
    ],
)
def test_resume_after_http_rejection(
    tmp_path, sample_example, monkeypatch, profile, status, message, retryable
):
    video = VideoModel(profile=profile, endpoint="http://localhost/generate")
    config = Config(video=video)
    folder = tmp_path / "job"
    save_plan(folder / "production")
    calls = []

    def stream(*args, **kwargs):
        calls.append(status)
        return nullcontext(httpx.Response(status, text=message))

    def generate(request, settings, output):
        http.render(Request("A bell", 5, "16:9", None, ()), settings, output)

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(runs, "generate", generate)
    monkeypatch.setattr(runs, "evaluate", lambda *args: {})
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        runs.Runner(tmp_path, config, 1).execute(sample_example, PROGRAM, folder)
    assert calls == [status]
    assert (folder / "submission.json").exists() == (not retryable)

    resumed = runs.Runner(tmp_path, config, 1)
    monkeypatch.setattr(runs, "generate", lambda request, settings, output: output.touch())
    if retryable:
        resumed.execute(sample_example, PROGRAM, folder)
        assert (folder / "production/final.mp4").is_file()
    else:
        with pytest.raises(RuntimeError, match="no confirmed output"):
            resumed.execute(sample_example, PROGRAM, folder)
    assert resumed.budget.summary()["reserved"] == 1
