"""Run and checkpoint complete examples and controlled stage substitutions."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from ..config import Config
from ..data.dataset import Example
from ..evaluation.evaluator import evaluate, inputs
from ..inference.pipeline import _run_plan, run
from ..models.video import generate
from ..models.video.http import GPUBusy
from ..runtime.workspace import ASSETS, program_hash, write_json


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def identity(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def snapshot(source: Path, target: Path):
    """Copy a source tree once and verify all file bytes before using it."""
    digest = program_hash(source)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent) as tmp:
            copy = Path(tmp) / "program"
            shutil.copytree(source, copy, ignore=shutil.ignore_patterns("__pycache__"))
            if program_hash(copy) != digest:
                raise ValueError("Program changed during snapshot.")
            copy.rename(target)
    if program_hash(target) != digest:
        raise ValueError("Snapshot fingerprint mismatch.")
    return digest


@dataclass(frozen=True)
class Run:
    example: Example
    program: Path
    folder: Path
    scores: dict | None

    @property
    def production(self):
        return self.folder / "production"

    @property
    def request(self):
        return read(self.production / "request.json")

    def record(self):
        result = read(self.production / "result.json")
        return {
            "task": self.example.name,
            "program_sha256": result["program_sha256"],
            "scene": result["scene"],
            "plan": result.get("plan"),
            "scores": self.scores,
        }


class VideoBudget:
    """One durable reservation per named generation job, shared by all threads."""

    def __init__(self, root: Path, limit: int):
        self.root = root
        self.file = root / "video_jobs.json"
        self.limit = limit
        self.lock = Lock()
        self.jobs = read(self.file) if self.file.is_file() else {}

    def reserve(self, folder, signature):
        key = folder.relative_to(self.root).as_posix()
        with self.lock:
            if key in self.jobs:
                if self.jobs[key] != signature:
                    raise ValueError("A video job cannot be reused with different inputs.")
                return
            if len(self.jobs) >= self.limit:
                raise RuntimeError("Video job limit reached. The current round remains incomplete.")
            self.jobs[key] = signature
            write_json(self.file, self.jobs)

    def summary(self):
        return {"reserved": len(self.jobs), "limit": self.limit}


def _reuse_scene(source: Run, production: Path):
    production.mkdir(parents=True, exist_ok=False)
    for name in ("proxy.mp4", "handoff.txt", "camera_trajectory.json"):
        if (source.production / name).exists():
            shutil.copyfile(source.production / name, production / name)
    if (source.production / "scene").is_dir():
        shutil.copytree(source.production / "scene", production / "scene")
    return read(source.production / "result.json")["scene"]


def _video_only(source: Run, program, config, production):
    scene = _reuse_scene(source, production)
    with TemporaryDirectory(prefix="planning-") as tmp:
        root = Path(tmp).resolve()
        base = root / "source"
        draft = None
        if (production / "proxy.mp4").exists():
            shutil.copytree(production / "scene", base / "case")
            lib = source.program / "f_code/lib"
            if lib.is_dir():
                shutil.copytree(lib, base / "lib")
            (base / "vendor").mkdir()
            shutil.copyfile(ASSETS / "three.module.js", base / "vendor/three.module.js")
            draft = {"snapshot_dir": str(base)}
        note = production / "handoff.txt"
        delivery = {
            "delivery": scene["delivery"],
            "draft": draft,
            "handoff_text": note.read_text() if note.is_file() else None,
        }
        plan = _run_plan(source.example.task, program, config, root / "plan", production, delivery)
        write_json(
            production / "result.json",
            {"program_sha256": program_hash(program), "scene": scene, "plan": plan},
        )


class Runner:
    def __init__(self, root: Path, config: Config, limit: int):
        self.root = root
        self.config = config
        self.budget = VideoBudget(root, limit)
        self._video_slot = Lock() if config.video.uses_cvm else nullcontext()

    def batch(self, examples, program, folder, repeats=1):
        jobs = [
            (example, program, folder / f"take-{i + 1:02d}" / example.name)
            for i in range(repeats)
            for example in examples
        ]
        with ThreadPoolExecutor(max_workers=self.config.evolution.workers) as pool:
            completed = list(pool.map(lambda args: self.execute(*args), jobs))
        return [completed[i : i + len(examples)] for i in range(0, len(jobs), len(examples))]

    def execute(self, example, program, folder, *, kind="run_full", source=None, override=None):
        if (self.root / "STOP").exists():
            raise RuntimeError("STOP is present. No new examples will run.")
        folder.mkdir(parents=True, exist_ok=True)
        production = folder / "production"
        signature = identity(
            [
                kind,
                example.fingerprint(),
                program_hash(program),
                override,
                source.folder if source else None,
            ]
        )
        state = folder / "job.json"
        if state.exists() and read(state)["identity"] != signature:
            raise ValueError("Job inputs changed.")
        if kind != "run_code_only":
            self.budget.reserve(folder, signature)
        if not state.is_file():
            write_json(state, {"identity": signature, "kind": kind})
        cached = folder / "evaluation/scores.json"
        if cached.is_file():
            return Run(example, program, folder, read(cached))
        request = production / "request.json"
        if kind == "run_code_only" and (production / "result.json").is_file():
            return Run(example, program, folder, None)
        if not request.exists() or not (production / "result.json").is_file():
            if production.exists():
                production.rename(folder / f"incomplete-{time.time_ns()}")
            if kind == "run_video_only":
                _video_only(source, program, self.config, production)
            elif kind == "resubmit":
                from .experiments import rewrite_request

                scene = _reuse_scene(source, production)
                plan = rewrite_request(source, override, production)
                write_json(
                    production / "result.json",
                    {"program_sha256": program_hash(program), "scene": scene, "plan": plan},
                )
            else:
                run(
                    example.task,
                    program,
                    self.config,
                    production,
                    stop_after="scene" if kind == "run_code_only" else "plan",
                )
        if kind == "run_code_only":
            return Run(example, program, folder, None)
        final, proxy = inputs(production)
        if not final.exists():
            marker = folder / "submission.json"
            if marker.exists() and not self.config.video.official:
                raise RuntimeError(
                    "An earlier generation has no confirmed output. Reconcile it before resuming."
                )
            with self._video_slot:
                write_json(marker, {"request": identity(read(request))})
                try:
                    generate(request, self.config.video, final)
                except GPUBusy:
                    marker.unlink(missing_ok=True)
                    raise
        scores = evaluate(example, final, proxy, self.config.judge, folder / "evaluation")
        return Run(example, program, folder, scores)
