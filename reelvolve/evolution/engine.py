"""Coordinate development, independent selection and resumable program improvement."""

from __future__ import annotations

import fcntl
import logging
import shutil
from pathlib import Path

from ..config import Config, check_url
from ..data.dataset import load_dataset
from ..evaluation.evaluator import check_model
from ..runtime.sandbox import check_sandbox
from ..runtime.workspace import write_json
from . import checks, sampling
from .improver import improve
from .replay import SelectionHistory
from .runs import Runner, identity, read, snapshot

LOG = logging.getLogger(__name__)


def _compact(group):
    return {
        run.example.name: {k: run.scores[k] for k in ("metrics", "tc_submetrics", "guards")}
        for run in group
    }


def _quota(size):
    hard = (size + 1) // 2
    easy = max(1, round(size / 8)) if size >= 3 else 0
    return {"hard": hard, "medium": size - hard - easy, "easy": easy}


class Evolution:
    """A manifest binds the task split, program snapshots, endpoints and resource limits."""

    def __init__(
        self,
        dataset: Path,
        program: Path,
        improver: Path,
        config: Config,
        *,
        sampling_file: Path | None = None,
    ):
        self.config = config
        self.settings = config.evolution
        self.program = program.resolve(strict=True)
        self.improver = improver.resolve(strict=True)
        self.initial_hash = checks.assert_program(self.program)
        checks.assert_sources(self.improver)
        for name in ("instruction.md", "policy.py"):
            if not (self.improver / name).is_file():
                raise ValueError(f"Missing improver file {name}.")
        examples = load_dataset(dataset)
        self.development = {k: v for k, v in examples.items() if v.split == "development"}
        self.selection = [v for v in examples.values() if v.split == "selection"]
        if len(self.development) < self.settings.development_size or len(self.selection) < 2:
            raise ValueError(
                "Supply enough development tasks for one round and at least two evaluation tasks."
            )
        seen = set()
        for item in examples.values():
            key = "".join(item.task.prompt.split()).casefold()
            if key in seen:
                raise ValueError("Duplicate prompts in the task manifest.")
            seen.add(key)
            config.video.check_inputs(item.task.duration, item.task.ratio, item.task.references)
        tiers = [item.tier for item in self.development.values()]
        if any(tiers) and not all(tiers):
            raise ValueError("Assign a tier to every development task or omit all tiers.")
        self.calibrate_tiers = not any(tiers) and len(tiers) >= 3
        self.sampling = read(sampling_file) if sampling_file else {}
        if not isinstance(self.sampling, dict) or set(self.sampling) - {
            "seed",
            "quota",
            "spatial_ids",
            "spatial_quota_schedule",
            "spatial_tier_quota",
            "spatial_cooldown_rounds",
        }:
            raise ValueError("Unsupported sampling settings.")
        if self.calibrate_tiers and self.sampling:
            raise ValueError("Provide development tiers in the manifest to use a sampling file.")
        quota = self.sampling.get("quota", _quota(self.settings.development_size))
        if (
            set(quota) != set(sampling.TIERS)
            or any(type(v) is not int or v < 0 for v in quota.values())
            or sum(quota.values()) != self.settings.development_size
        ):
            raise ValueError("The tier quota must sum to development_size.")
        if not set(self.sampling.get("spatial_ids", [])) <= self.development.keys():
            raise ValueError("Only development tasks may be scheduled.")
        self.dataset_hash = identity(
            [(item.name, item.split, item.tier, item.fingerprint()) for item in examples.values()]
        )
        self.improver_hash = identity(
            {
                str(p.relative_to(self.improver)): p.read_text()
                for p in self.improver.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            }
        )

    def plan(self):
        cfg = self.settings
        dev_count = len(self.development)
        selection_count = len(self.selection)
        baseline = selection_count * cfg.baseline_repeats
        tiering = dev_count * cfg.development_repeats if self.calibrate_tiers else 0
        repeated = cfg.development_size * cfg.development_repeats
        return {
            "rounds": cfg.rounds,
            "development": dev_count,
            "selection": selection_count,
            "initial_program": self.initial_hash,
            "tier_calibration_jobs": tiering,
            "selection_baseline_jobs": baseline,
            "development_jobs_per_round": repeated,
            "selection_jobs_per_candidate": selection_count,
            "experiment_limit_per_round": cfg.video_experiments,
            "video_job_upper_bound": baseline
            + tiering
            + cfg.rounds * (repeated + cfg.video_experiments + selection_count),
        }

    def run(self, root: Path, limit: int, *, resume=False):
        if type(limit) is not int or limit < 1:
            raise ValueError("Choose a positive --max-videos limit.")
        self.config.llm.check()
        self.config.improver.check("IMPROVER")
        check_model(self.config.judge)
        self.config.video.check()
        if self.settings.research_url:
            check_url(self.settings.research_url, "research_url")
        check_sandbox()
        root = root.resolve()
        if root.is_relative_to(self.program) or root.is_relative_to(self.improver):
            raise ValueError("Choose a run directory outside the source programs.")
        if resume and not (root / "run.json").is_file():
            raise ValueError("No saved run at this location.")
        root.mkdir(mode=0o700, parents=True, exist_ok=resume)
        with (root / "run.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("This run already has an active controller.") from None
            return self._continue(root, limit)

    def _initial_tiers(self, runner):
        cfg = self.settings
        quota = _quota(cfg.development_size)
        if self.calibrate_tiers:
            groups = runner.batch(
                list(self.development.values()),
                runner.root / "programs/f0",
                runner.root / "tiering",
                cfg.development_repeats,
            )
            samples = {
                k: [run.scores for group in groups for run in group if run.example.name == k]
                for k in self.development
            }
            return sampling.build_tier_state(
                sorted(self.development), samples, seed=cfg.seed, quota=quota
            )
        return {
            "tiers": {k: item.tier or "medium" for k, item in self.development.items()},
            "quota": quota,
            "seed": cfg.seed,
            "history": [],
            "uses": {},
            "demotions": [],
            **self.sampling,
        }

    def _continue(self, root, limit):
        cfg = self.settings
        registration = {
            "config_sha256": identity(self.config.model_dump()),
            "dataset_sha256": self.dataset_hash,
            "sampling_sha256": identity(self.sampling),
            "improver_sha256": self.improver_hash,
            "video_limit": limit,
            **self.plan(),
        }
        registration_path = root / "run.json"
        if registration_path.exists():
            saved = read(registration_path)
            if not isinstance(saved, dict) or any(
                key not in saved or saved[key] != value for key, value in registration.items()
            ):
                raise ValueError("The dataset, models, settings, program or budget changed.")
        write_json(registration_path, registration)
        snapshot(self.program, root / "programs/f0")
        if not (root / "improver").exists():
            shutil.copytree(
                self.improver, root / "improver", ignore=shutil.ignore_patterns("__pycache__")
            )
        checks.assert_sources(root / "improver")
        if (
            identity(
                {
                    str(p.relative_to(root / "improver")): p.read_text()
                    for p in (root / "improver").rglob("*")
                    if p.is_file() and "__pycache__" not in p.parts
                }
            )
            != self.improver_hash
        ):
            raise ValueError("The fixed improver snapshot changed.")
        runner = Runner(root, self.config, limit)
        state = root / "checkpoint.json"
        if state.exists():
            saved = read(state)
            history = SelectionHistory.load(saved["selection"])
            tiers = saved["sampling"]
        else:
            tiers = self._initial_tiers(runner)
            LOG.info("Evaluating the initial program on the evaluation set")
            samples = runner.batch(
                self.selection, root / "programs/f0", root / "baseline", cfg.baseline_repeats
            )
            history = SelectionHistory(
                [_compact(group) for group in samples], self.initial_hash, "programs/f0"
            )
            write_json(state, {"selection": history.export(), "sampling": tiers})
        for number in range(len(history.rounds) + 1, cfg.rounds + 1):
            if (root / "STOP").exists():
                raise RuntimeError("STOP is present. The checkpoint is ready to resume.")
            tag = f"r{number:02d}"
            folder = root / "rounds" / tag
            folder.mkdir(parents=True, exist_ok=True)
            plan = history.graph.schedule_round()
            ids, tiers = sampling.draw_round(tiers, number)
            parent = history.graph.nodes[plan["primary"]]
            parent_program = root / parent["f_path"]
            if checks.assert_program(parent_program) != parent["f_sha256"]:
                raise ValueError("The scheduled parent changed.")
            LOG.info("Round %s. Developing from %s", number, parent["id"])
            write_json(folder / "plan.json", {"plan": plan, "development": ids})
            groups = runner.batch(
                [self.development[k] for k in ids],
                parent_program,
                folder / "baseline",
                cfg.development_repeats,
            )
            baseline = {
                name: [run for group in groups for run in group if run.example.name == name]
                for name in ids
            }
            tiers, _ = sampling.apply_demotions(
                tiers,
                number,
                parent["f_sha256"],
                {name: [r.scores for r in runs] for name, runs in baseline.items()},
            )
            outcome = improve(
                history,
                runner,
                baseline,
                plan,
                number,
                folder,
                {k: v.task.prompt for k, v in self.development.items()},
            )
            record = {
                "round": number,
                "base_ref": outcome["base_ref"],
                "changes": outcome["changes"],
                "scores": None,
                "draft": outcome.get("draft"),
                "diff": f"rounds/{tag}/changes.patch",
            }
            if outcome["candidate"]:
                frozen = folder / "candidate"
                if checks.assert_program(frozen) != outcome["candidate"]:
                    raise ValueError("The frozen candidate changed.")
                LOG.info("Round %s. Evaluating the frozen candidate", number)
                candidate = runner.batch(self.selection, frozen, folder / "selection")[0]
                record.update(
                    program_sha256=outcome["candidate"],
                    path=f"rounds/{tag}/candidate",
                    scores=_compact(candidate),
                )
            decision = history.advance(record)
            if decision["decision"] == "promote_main":
                generation = history.graph.incumbent["generation"]
                snapshot(folder / "candidate", root / f"programs/f{generation}")
            write_json(folder / "selection.json", decision)
            write_json(
                folder / "feedback.json", decision.get("summary", {"decision": "no_candidate"})
            )
            write_json(state, {"selection": history.export(), "sampling": tiers})
            history.graph.save(root / "lineage.json")
            LOG.info("Round %s. %s", number, decision["decision"])
        leader = history.graph.incumbent
        snapshot(root / leader["f_path"], root / "best")
        result = {
            "program": "best",
            "sha256": leader["f_sha256"],
            "overall": leader["D"],
            "leader": leader["id"],
            "jobs": runner.budget.summary(),
            "rounds": history.graph.data["round_history"],
        }
        history.graph.save(root / "lineage.json")
        write_json(root / "replay.json", history.export())
        write_json(root / "results.json", result)
        return result
