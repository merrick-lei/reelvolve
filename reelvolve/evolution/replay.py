"""Rebuild program selection from per-task scores, without invoking a model."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from ..evaluation.config import METRICS
from ..runtime.workspace import write_json
from . import selection
from .lineage import CapabilityFrontierDAG


def calibrate(baseline):
    """Estimate the paired standard errors of the selection means from two baseline runs."""
    if len(baseline) < 2:
        return {}
    errors = {}
    for metric in METRICS:
        diffs = []
        for name in sorted(baseline[0]):
            a, b = (run[name]["metrics"][metric]["value"] for run in baseline[:2])
            if a is not None and b is not None:
                diffs.append((a - b) ** 2)
        if diffs:
            errors[metric] = f"{max(0.000001, math.sqrt(math.fsum(diffs)) / len(diffs)):.6f}"
    return {"frontier_dim_se": errors}


class SelectionHistory:
    """The full graph stays with the controller. Only coarse summaries reach the improver."""

    def __init__(self, baseline, initial_hash, initial_path, params=None):
        if not baseline or not baseline[0]:
            raise ValueError("Provide a nonempty baseline.")
        self.tasks = sorted(baseline[0])
        if any(sorted(row) != self.tasks for row in baseline):
            raise ValueError("The selection tasks must match in all baseline runs.")
        self.params = selection.parameters(params if params is not None else calibrate(baseline))
        self.leader = selection.merge_multi_run_scores(baseline, self.tasks)
        coords = selection.compute_node_coords(self.leader, self.tasks, self.params)
        if coords["n_tasks"] != len(self.tasks):
            raise ValueError("Incomplete selection baseline.")
        self.graph = CapabilityFrontierDAG.create_initial(
            f_sha256=initial_hash,
            f_path=initial_path,
            coords=coords,
            runs=len(baseline),
            selection_run_id=f"sel-n00-{len(baseline)}run",
        )
        self.baseline = baseline
        self.earlier = []
        self.rounds = []

    def advance(self, record):
        number = len(self.rounds) + 1
        if record.get("round", number) != number:
            raise ValueError("Rounds must be contiguous and start at one.")
        graph = self.graph
        plan = graph.schedule_round()
        candidate = record["scores"]
        reference = record.get("base_ref", "parent")
        changes = record.get("changes", {})
        if candidate is None:
            graph.record_refute(
                round_no=number,
                plan=plan,
                base_ref=reference,
                draft_info=record.get("draft"),
                changes=changes,
            )
            result = {"decision": "no_candidate", "plan": plan}
        else:
            if sorted(candidate) != self.tasks:
                raise ValueError("Candidate and baseline selection IDs differ.")
            result = selection.decide(
                self.leader,
                candidate,
                tasks=self.tasks,
                frontier_bars=graph.frontier_bars(),
                params=self.params,
            )
            if result["decision"] == "incomplete":
                raise ValueError(f"Incomplete selection at round {number}. {result.get('reason')}")
            summary = selection.coarse_summary(
                result, parent_run={"id": graph.incumbent["selection_run_id"]}, earlier=self.earlier
            )
            selection.validate_coarse_summary(summary, selection_ids=self.tasks)
            path = record.get("path", f"r{number:02d}")
            digest = (
                record.get("program_sha256")
                or hashlib.sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest()
            )
            promoting = result["decision"] == "promote_main"
            generation = (graph.incumbent["generation"] + 1) if promoting else None
            graph.admit_candidate(
                round_no=number,
                plan=plan,
                selection_decision=result,
                f_sha256=digest,
                f_path=path,
                frozen_f_path=path,
                diff_path=record.get("diff"),
                changes=changes,
                base_ref=reference,
                coarse_summary=summary,
                selection_run_id=f"sel-{graph.next_node_id()}-r{number:02d}",
                generation=generation,
                params=self.params,
            )
            if promoting:
                self.leader = candidate
            self.earlier.append({"round": number, "decision": {"summary": summary}})
            result.update(plan=plan, summary=summary)
        self.rounds.append(record)
        return result

    def export(self):
        root = self.graph.nodes["n00"]
        return {
            "initial_hash": root["f_sha256"],
            "initial_path": root["f_path"],
            "baseline": self.baseline,
            "parameters": self.params,
            "rounds": self.rounds,
        }

    @classmethod
    def load(cls, data):
        history = cls(
            data["baseline"],
            data.get("initial_hash", "baseline"),
            data.get("initial_path", "baseline"),
            data.get("parameters"),
        )
        for row in data["rounds"]:
            history.advance(row)
        return history


def replay(source: Path, output: Path):
    history = SelectionHistory.load(json.loads(source.read_text(encoding="utf-8")))
    output.mkdir(parents=True, exist_ok=False)
    history.graph.save(output / "lineage.json")
    overview = {
        "leader": history.graph.incumbent_id,
        "overall": history.graph.incumbent["D"],
        "rounds": history.graph.data["round_history"],
    }
    write_json(output / "results.json", overview)
    return overview
