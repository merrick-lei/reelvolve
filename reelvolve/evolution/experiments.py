"""Development-only probes and paired comparisons of immutable program snapshots."""

from __future__ import annotations

import difflib
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..inference.request import REF_RE, validate
from ..inference.video import build_assets
from ..runtime.workspace import write_json
from . import checks, compare, transforms
from .runs import Run, Runner, identity, read, snapshot


def rewrite_request(source: Run, options: dict, target: Path) -> dict:
    request = source.request
    attached = read(source.production / "result.json")["plan"]["references"]
    images = options.get("images", attached)
    text = options.get("text", request["prompt"])
    use_proxy = bool(request["proxy"])
    proxy = target / "proxy.mp4"
    toggles = options.get("toggles")
    if toggles is not None:
        if set(options) != {"toggles"} or not isinstance(toggles, dict):
            raise ValueError("Use toggles or manual overrides separately.")
        if set(toggles) == {"images"}:
            images = toggles["images"]
            if any(i not in attached for i in images):
                raise ValueError("The image toggle can only retain existing references.")

            def remap(match):
                if match[1] != "Image":
                    return match[0]
                original = attached[int(match[2]) - 1]
                return f"[@Image{images.index(original) + 1}]" if original in images else ""

            text = REF_RE.sub(remap, text)
        elif set(toggles) == {"handoff_text"} and toggles["handoff_text"] == "off":
            note = target / "handoff.txt"
            hand = note.read_text() if note.exists() else ""
            spans = [
                m
                for m in difflib.SequenceMatcher(
                    None, text, hand, autojunk=False
                ).get_matching_blocks()
                if m.size >= 40
            ]
            if not spans:
                raise ValueError("No handoff passages found.")
            for match in reversed(spans):
                text = text[: match.a] + text[match.a + match.size :]
        elif set(toggles) <= {"proxy", "proxy_from"} and toggles.get("proxy") in ("on", "off"):
            use_proxy = toggles["proxy"] == "on"
            if not use_proxy:
                text = text.replace("[@Video1]", "")
            elif "[@Video1]" not in text:
                text = "Use [@Video1] for spatial layout, timing and camera motion.\n" + text
        else:
            raise ValueError("Choose one supported input toggle.")
    elif "proxy" in options:
        action = options["proxy"]
        use_proxy = action != "none"
        if use_proxy:
            transforms.apply(source.production / "proxy.mp4", proxy, action)
    task = source.example.task
    if use_proxy and (not proxy.is_file() or "[@Video1]" not in text):
        raise ValueError("An attached proxy requires a video and its label.")
    assets = build_assets(
        task.references,
        images,
        proxy_path=proxy if use_proxy else None,
        proxy_duration=task.duration,
    )
    validate(text, assets, task.duration, task.ratio)
    files = []
    for i, index in enumerate(images, 1):
        original = task.references[index - 1]
        dest = target / "images" / f"{i:02d}{original.suffix.lower()}"
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(original, dest)
        files.append(dest.relative_to(target).as_posix())
    write_json(
        target / "request.json",
        {**request, "images": files, "prompt": text, "proxy": "proxy.mp4" if use_proxy else None},
    )
    return {"references": images, "use_proxy": use_proxy, "kind": "resubmit"}


def paired(parent, candidate, params=None):
    def by_field(runs, field):
        return {task: [run.scores[field] for run in group] for task, group in runs.items()}

    return compare.summarize(
        by_field(parent, "metrics"),
        by_field(candidate, "metrics"),
        sorted(candidate),
        parent_tc_submetrics=by_field(parent, "tc_submetrics"),
        candidate_tc_submetrics=by_field(candidate, "tc_submetrics"),
        parent_guards=by_field(parent, "guards"),
        candidate_guards=by_field(candidate, "guards"),
        selection_params=params,
    )


class Laboratory:
    def __init__(self, runner: Runner, folder: Path, workspace: Path, baseline, parent, params):
        self.runner = runner
        self.folder = folder
        self.workspace = workspace
        self.parent = parent
        self.baseline = baseline
        self.params = params
        self.settings = runner.config.evolution
        self.runs = {f"parent:{k}": group[0] for k, group in baseline.items()}
        self.log = folder / "experiments.json"
        self.history = read(self.log) if self.log.is_file() else {}
        self.attempted = False
        self.failure = None
        self.results = {}
        for record in self.history.values():
            if record.get("kind") != "compare" and "result" in record:
                self._restore(record)

    def _restore(self, record):
        label = record["label"]
        example = self.baseline[record["task"]][0].example
        snap = self.folder / "snapshots" / record["program"]
        result = Run(example, snap, self.folder / label, record["result"].get("scores"))
        self.runs[label] = result

    def counts(self):
        types = [item["kind"] for item in self.history.values()]
        return {
            "videos": sum(kind in ("run_full", "run_video_only", "resubmit") for kind in types),
            "scenes": types.count("run_code_only"),
        }

    def _schedule(self, query, changes, jobs):
        if not isinstance(query, dict):
            raise TypeError("Expected an experiment object.")
        kind = query.get("kind")
        if kind not in {"run_full", "run_code_only", "run_video_only", "resubmit"}:
            raise ValueError("Use run_full, run_code_only, run_video_only, resubmit or compare.")
        repeat = query.get("repeat", 0)
        if type(repeat) is not int or not 0 <= repeat <= 9:
            raise ValueError("repeat must be an integer from 0 to 9.")
        source = None
        if kind in ("run_video_only", "resubmit"):
            source = self.runs.get(query.get("source"))
            if not source:
                raise ValueError("Use a parent reference or a completed experiment label.")
            name = source.example.name
        else:
            name = query.get("task")
        if name not in self.baseline:
            raise ValueError("Choose a task in this round's development set.")
        role = query.get("f", "candidate")
        if role not in ("candidate", "parent"):
            raise ValueError("Choose candidate or parent.")
        program = (
            source.program
            if kind == "resubmit"
            else (self.parent if role == "parent" else self.workspace / "f")
        )
        sha = checks.assert_program(program)
        frozen = self.folder / "snapshots" / sha
        snapshot(program, frozen)
        options = (
            {k: v for k, v in query.items() if k in ("text", "proxy", "images", "toggles")}
            if kind == "resubmit"
            else None
        )
        # Public repeat indices start at zero. Saved sample slots start at one.
        key = identity([sha, kind, name, query.get("source"), options, repeat + 1])
        # Identical programs can still be sampled independently on each side.
        if (
            kind == "run_full"
            and key in changes
            and changes[key]["request"].get("f", "candidate") != role
        ):
            key = identity([key, role])
        if key in changes:
            existing = changes[key]
            label = existing["label"]
            if "result" not in existing:
                jobs[key] = (
                    self.baseline[name][0].example,
                    frozen,
                    self.folder / label,
                    kind,
                    source,
                    options,
                )
            return label
        label = f"exp{len(changes) + 1:03d}"
        changes[key] = {
            "kind": kind,
            "label": label,
            "program": sha,
            "request": query,
            "task": name,
        }
        jobs[key] = (
            self.baseline[name][0].example,
            frozen,
            self.folder / label,
            kind,
            source,
            options,
        )
        return label

    def execute(self, queries):
        if not isinstance(queries, list) or not 1 <= len(queries) <= 8:
            raise ValueError("Batch size must be between one and eight.")
        for query in queries:
            if not isinstance(query, dict):
                raise TypeError("Each experiment must be an object.")
            if query.get("kind") == "compare":
                extra = query.keys() - {"kind", "tasks", "candidate_runs", "parent_runs"}
                if extra:
                    raise ValueError(
                        f"compare does not accept {sorted(extra)}. "
                        "Use candidate_runs and parent_runs to request more samples."
                    )
        self.attempted = True
        changes = dict(self.history)
        jobs = {}
        replies = []
        comparisons = []
        for query in queries:
            if query.get("kind") != "compare":
                label = self._schedule(query, changes, jobs)
                replies.append(label)
                continue
            tasks = query.get("tasks", [])
            n, k = query.get("candidate_runs", 1), query.get("parent_runs", 0)
            if (
                not tasks
                or not isinstance(tasks, list)
                or len(set(tasks)) != len(tasks)
                or type(n) is not int
                or type(k) is not int
                or not 1 <= n <= 4
                or not 0 <= k <= 4
            ):
                raise ValueError(
                    "Use distinct tasks, 1–4 candidate runs, and 0–4 additional parent runs."
                )
            sha = checks.assert_program(self.workspace / "f")
            key = identity([sha, query])
            if key not in changes:
                pairs = {}
                for name in tasks:
                    pairs[name] = {
                        role: [
                            self._schedule(
                                {"kind": "run_full", "task": name, "f": role, "repeat": i},
                                changes,
                                jobs,
                            )
                            for i in range(count)
                        ]
                        for role, count in (("candidate", n), ("parent", k))
                    }
                changes[key] = {
                    "label": f"exp{len(changes) + 1:03d}",
                    "program": sha,
                    "kind": "compare",
                    "request": query,
                    "pairs": pairs,
                }
            elif "result" not in changes[key]:
                by_label = {item["label"]: item for item in changes.values()}
                for pair in changes[key]["pairs"].values():
                    for labels in (pair["candidate"], pair["parent"]):
                        for index, label in enumerate(labels):
                            request = by_label[label]["request"]
                            self._schedule({**request, "repeat": index}, changes, jobs)
            comparisons.append(key)
            replies.append(changes[key]["label"])
        kinds = [rec["kind"] for rec in changes.values()]
        if (
            sum(k in ("run_full", "resubmit", "run_video_only") for k in kinds)
            > self.settings.video_experiments
            or kinds.count("run_code_only") > self.settings.scene_experiments
        ):
            raise ValueError("This batch exceeds the round's experiment limits.")
        self.history = changes
        write_json(self.log, self.history)

        def execute(item):
            key, (example, program, folder, kind, source, options) = item
            return key, self.runner.execute(
                example, program, folder, kind=kind, source=source, override=options
            )

        try:
            with ThreadPoolExecutor(max_workers=self.settings.workers) as pool:
                for key, result in pool.map(execute, jobs.items()):
                    entry = self.history[key]
                    self.runs[entry["label"]] = result
                    entry["result"] = result.record()
                    write_json(self.log, self.history)
            for key in comparisons:
                entry = self.history[key]
                parents = {}
                candidates = {}
                for name, side in entry["pairs"].items():
                    parents[name] = [*self.baseline[name], *(self.runs[k] for k in side["parent"])]
                    candidates[name] = [self.runs[k] for k in side["candidate"]]
                entry["result"] = paired(parents, candidates, self.params)
            write_json(self.log, self.history)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            self.failure = exc
            raise RuntimeError("A development experiment could not be completed.") from exc
        lookup = {item["label"]: item for item in self.history.values()}
        return [self.describe(lookup[label]) for label in replies]

    def describe(self, record):
        label = record["label"]
        value = record["result"]
        target = self.workspace / "evidence" / label
        target.mkdir(exist_ok=True, parents=True)
        write_json(target / "result.json", value)
        if record["kind"] == "compare":
            return {
                "label": label,
                "overall": value["overall"],
                "pairs": record["pairs"],
                "guards": value["guards"],
            }
        run = self.runs[label]
        expose(run, target)
        scores = run.scores or {}
        return {
            "label": label,
            "task": run.example.name,
            "scores": scores.get("metrics"),
            "overall": scores.get("overall"),
            "path": f"evidence/{label}/result.json",
        }


def expose(run: Run, target: Path):
    """Expose only task-local production evidence. Credentials and provider receipts stay outside."""
    target.mkdir(parents=True, exist_ok=True)
    for name in (
        "request.json",
        "handoff.txt",
        "preview.jpg",
        "proxy.mp4",
        "final.mp4",
        "camera_trajectory.json",
    ):
        source = run.production / name
        if source.is_file():
            shutil.copyfile(source, target / name)
    if (run.production / "scene").is_dir():
        shutil.copytree(run.production / "scene", target / "scene", dirs_exist_ok=True)
