"""Controller, admission, split isolation and recovery invariants."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from reelvolve.config import Config
from reelvolve.data.dataset import DATASET_SPLITS, load_dataset
from reelvolve.evolution import checks, knowledge, sampling, selection
from reelvolve.evolution.engine import Evolution
from reelvolve.evolution.experiments import Laboratory
from reelvolve.evolution.replay import SelectionHistory, replay
from reelvolve.evolution.runs import Runner, VideoBudget
from reelvolve.runtime.workspace import program_hash

ROOT = Path(__file__).resolve().parents[1]


def scores(tc=0.7, mf=0.7, ar=0.7, vq=0.7, items=None):
    def entry(v):
        return {"value": v, "status": "ok"}

    return {
        name: {
            "metrics": {
                k: entry(v) for k, v in zip(("TC", "MF", "AR", "VQ"), (tc, mf, ar, vq), strict=True)
            },
            "tc_submetrics": {
                "TC_items": entry(items if items is not None else tc),
                "TC_cf": entry(tc),
            },
            "guards": {"undelivered": False, "critical_unusable": False, "Ref_Pass": 1},
        }
        for name in ["case_a", "case_b", "case_c"]
    }


def test_selection_replay_and_partial_feedback(tmp_path):
    original = scores()
    history = SelectionHistory([original, original], "start", "baseline")
    result = history.advance({"scores": scores(ar=0.9)})
    assert result["decision"] == "promote_main"
    assert history.graph.incumbent["D"] == pytest.approx(0.74)
    assert all(name not in json.dumps(result["summary"]) for name in original)
    history.advance({"scores": None})
    assert history.advance({"scores": original})["decision"] == "archive"
    path = tmp_path / "replay.json"
    path.write_text(json.dumps(history.export()))
    summary = replay(path, tmp_path / "out")
    assert summary["leader"] == "n01"
    assert summary["rounds"] == history.graph.data["round_history"]


def test_frontier_keeps_specialists():
    history = SelectionHistory([scores(), scores()], "start", "baseline")
    decision = history.advance({"scores": scores(tc=0.66, ar=0.8)})
    assert decision["decision"] == "admit_frontier"
    assert history.graph.frontiers["AR"] == "n01"
    assert history.graph.incumbent_id == "n00"
    plan = history.graph.schedule_round()
    assert plan["op"] == "merge"
    assert plan["secondary"] == "n01"
    history.advance({"scores": scores(tc=0.74, ar=0.78)})
    assert history.graph.incumbent_id == "n02"


def test_checklist_and_delivery_guards():
    baseline = scores()
    result = selection.decide(baseline, scores(tc=0.72, items=0.60), tasks=list(baseline))
    assert result["decision"] == "archive"
    assert result["failed_rule"] == "guard_tc_items_floor"
    broken = scores(tc=0.9)
    for row in broken.values():
        row["guards"]["critical_unusable"] = True
    result = selection.decide(baseline, broken, tasks=list(baseline))
    assert result["failed_rule"] == "guard_delivery_unusable"


def test_replay_refuses_missing_tasks():
    history = SelectionHistory([scores()], "start", "baseline")
    incomplete = scores()
    del incomplete["case_b"]
    with pytest.raises(ValueError):
        history.advance({"scores": incomplete})
    assert history.graph.incumbent_id == "n00"


def test_manifest_splits(tmp_path, task_manifest):
    examples = load_dataset(task_manifest)
    assert set(DATASET_SPLITS) == {"development", "selection"}
    assert {item.split for item in examples.values()} == set(DATASET_SPLITS)
    manifest = tmp_path / "tasks.jsonl"
    row = {"task": "task.json", "rubric": "rubric.json", "split": "unknown"}
    manifest.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid split"):
        load_dataset(manifest)


def test_evolution_estimate_and_fixed_roles(task_manifest):
    settings = Config.load(ROOT / "configs/example.yaml")
    run = Evolution(task_manifest, ROOT / "programs/f0", ROOT / "improvers/m", settings)
    assert set(run.development).isdisjoint(e.name for e in run.selection)
    assert run.plan()["video_job_upper_bound"] == 14
    assert program_hash(ROOT / "programs/f0") == run.initial_hash


def test_development_job_cannot_request_a_selection_task(tmp_path):
    settings = Config.load(ROOT / "configs/example.yaml")
    lab = Laboratory(
        Runner(tmp_path, settings, 2),
        tmp_path / "experiments",
        tmp_path / "work",
        {},
        ROOT / "programs/f0",
        {},
    )
    with pytest.raises(ValueError, match="development set"):
        lab.execute([{"kind": "run_full", "task": "not_in_development"}])
    assert lab.runner.budget.summary()["reserved"] == 0


def test_difficulty_sampling_is_deterministic():
    state = {
        "tiers": {
            f"dev_{i}": tier for i, tier in enumerate(["hard"] * 6 + ["medium"] * 4 + ["easy"] * 3)
        }
    }
    names, after = sampling.draw_round(state, 1)
    assert names == sampling.draw_round(state, 1)[0]
    assert len(set(names)) == 8
    assert [state["tiers"][key] for key in names].count("hard") == 4
    assert len(after["history"]) == 1 and "history" not in state


def test_repeated_reservations_and_changed_inputs(tmp_path):
    budget = VideoBudget(tmp_path, 1)
    budget.reserve(tmp_path / "a", "digest")
    restored = VideoBudget(tmp_path, 1)
    restored.reserve(tmp_path / "a", "digest")
    with pytest.raises(ValueError):
        restored.reserve(tmp_path / "a", "different")
    with pytest.raises(RuntimeError):
        restored.reserve(tmp_path / "b", "digest")


def test_hypothesis_continuity_and_task_specific_edits():
    row = {
        "id": "motion",
        "opened_round": 1,
        "last_updated_round": 1,
        "status": "open",
        "statement": "Frame inspection helps.",
        "evidence": [],
        "next_test": "Vary sample density.",
    }
    assert not knowledge.validate_hypotheses([row], [], round_no=1)
    assert knowledge.validate_hypotheses([], [row], round_no=2)
    assert knowledge.validate_hypotheses([row], [row], round_no=2)
    prompt = "Two ceramic spheres cross a wooden bridge"
    assert checks.special_cases(prompt, {"dev_01": prompt})
    assert checks.special_cases("dev_01", {"dev_01": prompt})


def test_symlinks_are_rejected_before_testing(tmp_path):
    (tmp_path / "external").symlink_to(ROOT / "programs/f0")
    with pytest.raises(ValueError):
        checks.assert_program(tmp_path)


@pytest.mark.parametrize("missing", ["both", "incumbent", "candidate"])
def test_selection_requires_checklist_scores_on_paired_tasks(missing):
    base = scores()
    candidate = scores(ar=0.8, items=0.6)
    for row in candidate.values():
        row["tc_submetrics"]["TC_cf"]["value"] = 14 / 15
    assert selection.decide(base, candidate, tasks=list(base))["decision"] == "archive"

    for side, group in (("incumbent", base), ("candidate", candidate)):
        if missing in ("both", side):
            for row in group.values():
                del row["tc_submetrics"]["TC_items"]
    result = selection.decide(base, candidate, tasks=list(base))
    assert result["decision"] == "incomplete"
    assert result["reason_code"] == "incomplete_scores"
    assert result["admitted_dims"] == []
    assert result["guards"]["invalid"] == [{"task": t, "metric": "TC_items"} for t in base]


def test_replay_rejects_incomplete_checklist_without_advancing():
    history = SelectionHistory([scores()], "start", "baseline")
    candidate = scores(ar=0.9)
    candidate["case_b"]["tc_submetrics"].pop("TC_items")
    with pytest.raises(ValueError, match="TC_items"):
        history.advance({"scores": candidate})
    assert not history.rounds and not history.graph.data["round_history"]
    assert history.graph.incumbent_id == "n00"


def test_incomplete_take_cannot_disappear_into_a_baseline_average():
    second = scores()
    del second["case_b"]["tc_submetrics"]["TC_items"]
    with pytest.raises(ValueError, match="TC_items"):
        SelectionHistory([scores(), second], "start", "baseline")


def test_platform_exclusions_still_allow_complete_pairs():
    second = scores()
    second["case_a"] = {"metrics": selection.platform_row()}
    history = SelectionHistory([scores(), second], "start", "baseline")
    candidate = scores(ar=0.85)
    candidate["case_c"] = {"metrics": selection.platform_row()}
    assert history.advance({"scores": candidate})["decision"] == "promote_main"


@pytest.fixture
def development_lab(tmp_path, monkeypatch, sample_example):
    from shutil import copytree

    from reelvolve.evolution.runs import Run

    task = sample_example
    parent = ROOT / "programs/f0"
    work = tmp_path / "work"
    copytree(parent, work / "f")
    (work / "f/README.md").write_text("Test program")
    runner = Runner(tmp_path, Config(), 20)
    baseline = Run(task, parent, tmp_path / "baseline", scores()["case_a"])
    lab = Laboratory(runner, tmp_path / "lab", work, {task.name: [baseline]}, parent, {})
    calls = []

    def execute(example, program, folder, **kwargs):
        calls.append(folder.name)
        production = folder / "production"
        production.mkdir(parents=True)
        record = {"program_sha256": program_hash(program), "scene": {}}
        (production / "result.json").write_text(json.dumps(record))
        return Run(example, program, folder, scores()["case_a"])

    monkeypatch.setattr(runner, "execute", execute)
    return lab, calls


@pytest.mark.parametrize("extra", [{"repeat": 1}, {"repeat": 0}, {"candidate_run": 2}])
def test_compare_rejects_unsupported_options_before_dispatch(development_lab, extra):
    lab, calls = development_lab
    with pytest.raises(ValueError, match="candidate_runs"):
        lab.execute([{"kind": "compare", "tasks": ["case_0"], **extra}])
    assert not calls and not lab.history and not lab.log.exists()
    assert not lab.attempted
    assert lab.runner.budget.summary()["reserved"] == 0


def test_compare_reuses_only_requested_samples(development_lab):
    lab, calls = development_lab
    single = {"kind": "run_full", "task": "case_0"}
    compare = {"kind": "compare", "tasks": ["case_0"]}
    first = lab.execute([single])[0]["label"]
    assert lab.execute([{**single, "repeat": 0}])[0]["label"] == first
    assert lab.execute([compare])[0]["pairs"]["case_0"]["candidate"] == [first]
    assert len(calls) == 1
    with pytest.raises(ValueError, match="repeat"):
        lab.execute([{**compare, "repeat": 1}])
    assert len(calls) == 1 and len(lab.history) == 2
    second = lab.execute([{**single, "repeat": 1}])[0]["label"]
    assert first != second and len(calls) == 2
    more = {**compare, "candidate_runs": 2, "parent_runs": 1}
    pairs = lab.execute([more])[0]["pairs"]["case_0"]
    assert pairs["candidate"] == [first, second]
    assert len(pairs["parent"]) == 1
    assert lab.execute([more])[0]["pairs"]["case_0"] == pairs
    assert len(calls) == 3


def test_identical_programs_get_independent_parent_and_candidate_samples(development_lab):
    lab, calls = development_lab
    (lab.workspace / "f/README.md").unlink()
    query = {"kind": "compare", "tasks": ["case_0"], "candidate_runs": 2, "parent_runs": 2}
    pairs = lab.execute([query])[0]["pairs"]["case_0"]
    assert len(set(pairs["candidate"] + pairs["parent"])) == 4
    assert lab.execute([query])[0]["pairs"]["case_0"] == pairs
    assert len(calls) == 4


@pytest.mark.parametrize("repeat", [True, -1, 10, 0.5])
def test_individual_runs_validate_repeat_before_sampling(development_lab, repeat):
    lab, calls = development_lab
    with pytest.raises(ValueError, match="repeat"):
        lab.execute([{"kind": "run_full", "task": "case_0", "repeat": repeat}])
    assert not calls and not lab.history


def test_resuming_comparison_reuses_completed_slots(development_lab):
    lab, calls = development_lab
    query = {"kind": "compare", "tasks": ["case_0"], "candidate_runs": 2}
    pairs = lab.execute([query])[0]["pairs"]
    records = json.loads(lab.log.read_text())
    for record in records.values():
        if record["kind"] == "compare":
            del record["result"]
        else:
            record["request"]["repeat"] += 1
    lab.log.write_text(json.dumps(records))
    resumed = Laboratory(lab.runner, lab.folder, lab.workspace, lab.baseline, lab.parent, {})
    assert resumed.execute([query])[0]["pairs"] == pairs
    assert len(calls) == 2
