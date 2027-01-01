"""Run the fixed improvement program against development evidence only."""

from __future__ import annotations

import difflib
import json
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from ..config import check_url, env_value
from ..inference import renderer
from ..inference.instructions import CODE_SPEC_TEMPLATE, VIDEO_SPEC_TEMPLATE
from ..inference.tools.session import Session, ToolError, uniform_times
from ..models.llm.client import Client
from ..runtime.worker import run_stage
from ..runtime.workspace import program_hash, write_json
from . import checks, compare, knowledge
from .experiments import Laboratory, expose
from .runs import read, snapshot


def _result(data):
    return {"text": json.dumps(data, ensure_ascii=False, default=str)}


def _inside(root: Path, name: str):
    target = (root / name).resolve()
    if (
        Path(name).is_absolute()
        or not target.is_relative_to(root.resolve())
        or target == root.resolve()
    ):
        raise ToolError("Choose a path inside the workspace.")
    return target


def _note(root, name):
    path = _inside(root, name)
    return path.read_text(encoding="utf-8")[:10000] if path.is_file() else ""


def _diff(parent, candidate):
    chunks = []
    for rel in checks.changed_files(parent, candidate):

        def lines(root, rel=rel):
            p = root / rel
            return p.read_text().splitlines(keepends=True) if p.is_file() else []

        chunks.extend(
            difflib.unified_diff(
                lines(parent), lines(candidate), f"parent/{rel}", f"candidate/{rel}"
            )
        )
    return "".join(chunks)


def _snapshot_program(source, target):
    digest = checks.assert_program(source)
    if snapshot(source, target) != digest:
        raise ValueError("The program changed during capture.")
    return digest


def _working_copy(source, target):
    _snapshot_program(source, target)
    for path in [target, *target.rglob("*")]:
        path.chmod(0o700 if path.is_dir() else 0o600)


class ImprovementSession(Session):
    tools = (
        "start_from",
        "write_file",
        "digest",
        "frames",
        "experiments",
        "rescore",
        "run_f_tests",
        "budget",
        "submit",
    )
    readonly = ("parent", "digest", "evidence", "lineage", "knowledge", "skills", "base_docs")

    def __init__(self, lab, number, points, previous, dev_prompts):
        config = lab.runner.config
        self.lab = lab
        self.workspace = lab.workspace
        self.number = number
        self.base_ref = "parent"
        self.points = points
        self.previous = previous
        self.dev_prompts = dev_prompts
        self.research = {"web_search": 0, "web_fetch": 0}
        if config.evolution.research_url:
            self.tools += ("web_search", "web_fetch")
        if (self.workspace / "secondary").exists():
            self.readonly += ("secondary", "secondary_diff.patch", "merge_brief.md")
        self.waiting = 0.0
        self.extra_timeout = (
            config.evolution.video_experiments + config.evolution.scene_experiments
        ) * (
            config.video.timeout_seconds
            + 60 * (config.scene_limits.minutes + config.plan_limits.minutes)
            + 2 * config.judge.timeout_seconds
        ) + 300
        super().__init__(
            None,
            lab.folder / "session",
            Client(config.improver, config.improver_limits, role="IMPROVER"),
            "m",
            config.improver_limits.minutes * 60,
        )

    def elapsed(self):
        return super().elapsed() - self.waiting

    def tool_tick(self, tool=""):
        return self.condense_due()

    def tool_start_from(self, ref):
        if self.lab.attempted or self.state.get("started_from") or ref not in self.points:
            raise ToolError("Select one listed starting point before editing or experimenting.")
        candidate = self.workspace / "f"
        if checks.assert_program(candidate) != program_hash(self.lab.parent):
            raise ToolError("The working program has already changed.")
        shutil.rmtree(candidate)
        _working_copy(self.points[ref], candidate)
        self.base_ref = ref
        self.state["started_from"] = ref
        return _result({"start": ref})

    def tool_write_file(self, path, content):
        target = _inside(self.workspace, path)
        rel = target.relative_to(self.workspace)
        if rel.parts[0] not in {"f", "skills_draft"} and str(rel) not in {
            "submission.md",
            "notes.md",
            "handover.md",
            "hypotheses.json",
        }:
            raise ToolError("Only program files, skills and round notes are writable.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return _result({"written": str(rel)})

    def tool_digest(self, task=None):
        digest = read(self.workspace / "digest/digest.json")
        if task is not None and task not in digest:
            raise ToolError("Unknown development task.")
        return _result(digest if task is None else digest[task])

    def tool_rescore(self, ref):
        run = self.lab.runs.get(ref)
        if not run or not run.scores:
            raise ToolError("No stored judgment for that reference.")
        return _result(run.scores)

    def tool_frames(self, video, times=None, crop=None):
        ref, _, kind = video.rpartition(":")
        run = self.lab.runs.get(ref)
        if not run or kind not in {"final", "proxy", "both"}:
            raise ToolError("Use a completed development run and a stream name.")
        streams = ["proxy", "final"] if kind == "both" else [kind]
        pictures = []
        labels = []
        info = {}
        for stream in streams:
            path = run.production / f"{stream}.mp4"
            if not path.is_file():
                raise ToolError(f"No {stream} available.")
            info[stream] = renderer.video_info(path)
        first = info[streams[-1]]
        if times is None:
            times = uniform_times(first["frames"], first["fps"], min(12, 16 // len(streams)))
        if not isinstance(times, list) or not 1 <= len(times) <= 16 // len(streams):
            raise ToolError("Choose up to 16 frames total.")
        times = renderer.check_times(times, first["frames"], first["fps"])
        for stream in streams:
            details = info[stream]
            indices = [
                round(t * first["fps"] * (details["frames"] - 1) / max(1, first["frames"] - 1))
                for t in times
            ]
            pictures.extend(renderer.video_frames(run.production / f"{stream}.mp4", indices))
            labels.extend(f"{stream} {t:.2f} s" for t in times)
        if len(streams) == 2:
            order = [j for i in range(len(times)) for j in (i, i + len(times))]
            pictures = [pictures[i] for i in order]
            labels = [labels[i] for i in order]
        return {"text": video, "images": [renderer.contact_sheet(pictures, labels, crop)]}

    def tool_experiments(self, requests):
        if self.lab.failure:
            raise ToolError("Experiment unavailable. End this session.")
        started = time.monotonic()
        try:
            return _result(self.lab.execute(requests))
        except RuntimeError as exc:
            self.end_stage("experiment_error")
            raise ToolError("A development job was interrupted.") from exc
        finally:
            self.waiting += time.monotonic() - started

    def tool_budget(self):
        return _result(
            {
                "model": self.gateway.summary(),
                "time_seconds": round(self.elapsed(), 1),
                "limits": self.time_limit_s,
                "experiments": self.lab.counts(),
                "research": self.research,
            }
        )

    def _research(self, operation, value, cap):
        if self.research[operation] >= cap:
            raise ToolError("Research request limit reached.")
        self.research[operation] += 1
        headers = {}
        if key := env_value("REELVOLVE_RESEARCH_API_KEY"):
            headers["Authorization"] = "Bearer " + key
        try:
            response = httpx.post(
                self.lab.settings.research_url,
                headers=headers,
                json={"operation": operation, "input": value},
                timeout=45,
                trust_env=False,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            raise ToolError("Research request failed.") from None
        return {"text": response.text[:20000]}

    def tool_web_search(self, query):
        return self._research("web_search", query, self.lab.settings.max_searches)

    def tool_web_fetch(self, url):
        check_url(url.split("?")[0], "public URL")
        return self._research("web_fetch", url, self.lab.settings.max_fetches)

    def tool_run_f_tests(self):
        return _result(checks.test_program(self.workspace / "f"))

    def hypotheses(self):
        current = knowledge.load_hypotheses(_inside(self.workspace, "hypotheses.json"))
        errors = knowledge.validate_hypotheses(
            current,
            self.previous,
            round_no=self.number,
            dev_prompts=self.dev_prompts,
            handover_text=_note(self.workspace, "handover.md"),
        )
        if errors:
            raise ToolError(" | ".join(errors[:6]))
        return current

    def tool_submit(self):
        candidate = self.workspace / "f"
        fingerprint = checks.assert_program(candidate)
        changes = checks.changed_files(self.lab.parent, candidate)
        if not changes:
            raise ToolError("The candidate is unchanged.")
        hits = checks.special_cases(
            checks.added_text(self.lab.parent, candidate, changes), self.dev_prompts
        )
        if hits:
            raise ToolError("Remove task-specific text. " + " | ".join(hits[:3]))
        evidence = [
            rec
            for rec in self.lab.history.values()
            if rec["program"] == fingerprint and "result" in rec
        ]
        full = [
            e
            for e in evidence
            if e["kind"] == "run_full" and (e["result"].get("scores") or {}).get("complete")
        ]
        comparisons = [e["result"]["overall"]["D"] for e in evidence if e["kind"] == "compare"]
        if not full or not comparisons:
            raise ToolError("Compare this exact candidate on development tasks before submission.")
        submission = _note(self.workspace, "submission.md")
        if any(
            checks._composite_d_within_noise_or_negative(d) for d in comparisons
        ) and not checks._has_within_noise_explanation(submission):
            raise ToolError(
                "Add a line starting with 'Submitting within noise because:' to submission.md."
            )
        if not _note(self.workspace, "handover.md").strip():
            raise ToolError("Write handover.md for the next round.")
        self.hypotheses()
        frozen = self.lab.folder / "snapshots" / fingerprint
        if checks.assert_program(frozen) != fingerprint:
            raise ToolError("The tested snapshot is unavailable.")
        result = checks.test_program(frozen)
        if not result["passed"]:
            raise ToolError(" | ".join(result["errors"][:3]))
        _snapshot_program(frozen, self.lab.folder.parent / "candidate")
        capture = self.lab.folder.parent / "submitted_notes"
        capture.mkdir(exist_ok=True)
        for name in ("handover.md", "notes.md", "submission.md"):
            (capture / name).write_text(_note(self.workspace, name))
        write_json(capture / "hypotheses.json", self.hypotheses())
        write_json(
            self.lab.folder.parent / "accepted.json",
            {"sha256": fingerprint, "base_ref": self.base_ref, "checks": result},
        )
        self.end_stage("submitted")
        return {"text": "Candidate frozen for independent selection.", "finish": True}


def seed_workspace(work, history, runner, baseline, plan, number, previous):
    root = runner.root
    graph = history.graph
    for name in (
        "digest",
        "evidence",
        "knowledge",
        "lineage",
        "skills",
        "base_docs",
        "skills_draft",
    ):
        (work / name).mkdir(parents=True, exist_ok=True)
    parent = root / graph.nodes[plan["primary"]]["f_path"]
    _snapshot_program(parent, work / "parent")
    _working_copy(parent, work / "f")
    points = {"parent": parent}
    for node in graph.nodes.values():
        if not node.get("f_path"):
            continue
        program = root / node["f_path"]
        if program_hash(program) != node["f_sha256"]:
            raise RuntimeError("A recorded program changed.")
        points[node["id"]] = program
        if node["round"]:
            tag = f"r{node['round']:02d}"
            points[tag + ("-draft" if node["status"] == "refuted" else "")] = program
    available = [{"ref": ref, "sha256": program_hash(program)} for ref, program in points.items()]
    write_json(work / "lineage/starting_points.json", available)
    (work / "lineage/dag_summary.md").write_text(graph.render_dag_summary_md())
    for i in range(1, number):
        name = f"r{i:02}"
        earlier = root / "rounds" / name
        shutil.copytree(earlier / "knowledge", work / "knowledge" / name)
        shutil.copytree(earlier / "knowledge/skills", work / "skills", dirs_exist_ok=True)
        for filename in ("feedback.json", "changes.patch"):
            shutil.copyfile(earlier / filename, work / "lineage" / (name + Path(filename).suffix))
        shutil.copyfile(earlier / "knowledge/handover.md", work / "lineage" / (name + ".md"))
    write_json(work / "hypotheses.json", previous)
    base = work / "base_docs"
    (base / "spec_f_code.md").write_text(CODE_SPEC_TEMPLATE)
    (base / "spec_f_video.md").write_text(VIDEO_SPEC_TEMPLATE)
    shutil.copyfile(Path(__file__).with_name("interface.md"), base / "f_interface.md")
    digest = {}
    briefs = []
    for tid, runs in baseline.items():
        example = runs[0].example
        records = [r.record() for r in runs]
        digest[tid] = {"prompt": example.task.prompt, "rubric": example.rubric, "runs": records}
        means = compare.mean_metrics([r.scores["metrics"] for r in runs])
        briefs.append(
            {
                "id": tid,
                "tier": example.tier or "unassigned",
                "metric": "overall",
                "parent_scores": {k: round(v["value"], 4) for k, v in means.items()},
            }
        )
        for take, r in enumerate(runs, 1):
            folder = work / "evidence" / tid / f"take-{take:02}"
            expose(r, folder)
            write_json(folder / "scores.json", r.scores)
        refs = work / "evidence" / tid / "references"
        refs.mkdir()
        for i, image in enumerate(example.task.references, 1):
            shutil.copyfile(image, refs / f"{i:02}{image.suffix.lower()}")
    write_json(work / "digest/digest.json", digest)
    lines = [
        "# Development results",
        "Read digest.json for each observation, video request and session summary.",
    ]
    for item in briefs:
        lines += [
            f"## {item['id']}",
            digest[item["id"]]["prompt"],
            json.dumps(item["parent_scores"]),
        ]
    (work / "digest/digest.md").write_text("\n\n".join(lines))
    payload = {
        "round": number,
        "round_plan": plan,
        "tasks": briefs,
        "starting_points": available,
        "dag_summary_path": "lineage/dag_summary.md",
        "earlier_rounds": list(range(1, number)),
        "limits": {
            "video_experiments": runner.config.evolution.video_experiments,
            "scene_experiments": runner.config.evolution.scene_experiments,
            "improver": runner.config.improver_limits.model_dump(),
            "scene": runner.config.scene_limits.model_dump(),
            "plan": runner.config.plan_limits.model_dump(),
        },
    }
    if plan["secondary"]:
        secondary = points[plan["secondary"]]
        _snapshot_program(secondary, work / "secondary")
        (work / "secondary_diff.patch").write_text(_diff(parent, secondary))
        changes = sorted(checks.changed_files(parent, secondary))
        (work / "merge_brief.md").write_text(
            graph.render_merge_brief_md(round_no=number, plan=plan, diff_files=changes)
        )
        payload["merge_inputs"] = {
            "brief": "merge_brief.md",
            "diff": "secondary_diff.patch",
            "secondary_dir": "secondary",
        }
    return points, payload


def retain(session, folder):
    work = session.workspace
    notes = folder / "knowledge"
    notes.mkdir(exist_ok=True)
    for name in ("handover.md", "notes.md", "submission.md"):
        (notes / name).write_text(_note(work, name))
    try:
        current = session.hypotheses()
    except (ValueError, TypeError, ToolError) as exc:
        current = session.previous
        write_json(folder / "hypothesis_errors.json", {"error": str(exc)})
    write_json(notes / "hypotheses.json", current)
    write_json(notes / "experiments.json", list(session.lab.history.values()))
    skills = work / "skills_draft"
    if skills.exists():
        checks.assert_sources(skills)
        shutil.copytree(skills, notes / "skills", dirs_exist_ok=True)
    else:
        (notes / "skills").mkdir(exist_ok=True)
    shutil.copytree(work / "digest", notes / "digest", dirs_exist_ok=True)
    accepted = folder / "accepted.json"
    frozen = folder / "candidate"
    if accepted.is_file():
        decision = read(accepted)
        if program_hash(frozen) != decision["sha256"]:
            raise ValueError("Candidate changed after submission.")
        result = {"base_ref": decision["base_ref"], "candidate": decision["sha256"]}
    else:
        frozen = work / "f"
        result = {"base_ref": session.base_ref, "candidate": None}
        try:
            if checks.assert_program(frozen) != program_hash(session.points[session.base_ref]):
                digest = _snapshot_program(frozen, folder / "draft")
                result["draft"] = {
                    "sha256": digest,
                    "path": f"rounds/r{session.number:02d}/draft",
                    "ref": f"r{session.number:02d}-draft",
                }
        except (ValueError, OSError):
            frozen = session.lab.parent
    result["changes"] = checks.changed_files(session.lab.parent, frozen)
    (folder / "changes.patch").write_text(_diff(session.lab.parent, frozen))
    write_json(folder / "improvement.json", result)
    return result


def improve(history, runner, baseline, plan, number, folder, dev_prompts):
    marker = folder / "improvement.json"
    if marker.exists():
        return read(marker)
    if (folder / "accepted.json").exists():
        captured = read(folder / "accepted.json")
        if program_hash(folder / "candidate") != captured["sha256"]:
            raise ValueError("Frozen candidate changed.")
        parent = runner.root / history.graph.nodes[plan["primary"]]["f_path"]
        notes = folder / "knowledge"
        (notes / "skills").mkdir(parents=True, exist_ok=True)
        for name in ("handover.md", "notes.md", "submission.md", "hypotheses.json"):
            shutil.copyfile(folder / "submitted_notes" / name, notes / name)
        (folder / "changes.patch").write_text(_diff(parent, folder / "candidate"))
        result = {
            "base_ref": captured["base_ref"],
            "candidate": captured["sha256"],
            "changes": checks.changed_files(parent, folder / "candidate"),
        }
        write_json(marker, result)
        return result
    previous = []
    if number > 1:
        previous = read(runner.root / f"rounds/r{number - 1:02d}/knowledge/hypotheses.json")
    with TemporaryDirectory(prefix="improve-") as temp:
        tmp = Path(temp).resolve()
        work = tmp / "workspace"
        shutil.copytree(runner.root / "improver", tmp / "program/m")
        points, payload = seed_workspace(work, history, runner, baseline, plan, number, previous)
        lab = Laboratory(
            runner, folder / "development", work, baseline, points["parent"], history.params
        )
        session = ImprovementSession(lab, number, points, previous, dev_prompts)
        for key, run in lab.runs.items():
            if not key.startswith("parent:"):
                expose(run, work / "evidence" / key)
        if lab.history:
            write_json(work / "evidence/earlier_experiments.json", list(lab.history.values()))
        specification = Path(__file__).with_name("spec.md").read_text()
        specification += f"\nVideo backend: {runner.config.video.model}. Research tools enabled: {bool(runner.config.evolution.research_url)}."
        details = run_stage(session, tmp / "program", work, payload, specification)
        write_json(folder / "improver.json", details)
        if lab.failure:
            raise RuntimeError("Development experiment interrupted.") from lab.failure
        return retain(session, folder)
