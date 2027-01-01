"""Local video tasks paired with human-reviewed evaluation rubrics."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..evaluation.rubric import validate
from .task import Task

DATASET_SPLITS = ("development", "selection")


@dataclass(frozen=True)
class Example:
    name: str
    task: Task
    rubric: dict
    split: str = "evaluation"
    tier: str | None = None

    @classmethod
    def load(cls, task_file: Path, rubric_file: Path, **kwargs):
        task = Task.load(task_file)
        rubric = json.loads(rubric_file.read_text(encoding="utf-8"))
        name = rubric.get("task_id") if isinstance(rubric, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", name):
            raise ValueError("Use a simple task_id in each rubric.")
        errors, _ = validate(
            rubric,
            {
                "id": name,
                "prompt": task.prompt,
                "duration_sec": task.duration,
                "references": task.references,
            },
        )
        if errors:
            raise ValueError(f"Invalid rubric for {name}. " + " | ".join(errors[:6]))
        return cls(name, task, rubric, **kwargs)

    def fingerprint(self):
        refs = [hashlib.sha256(p.read_bytes()).hexdigest() for p in self.task.references]
        body = [self.task.public(), self.rubric, refs]
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def load_dataset(path: Path) -> dict[str, Example]:
    """Resolve paths relative to the JSONL manifest, and image paths relative to each task."""
    result = {}
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if (
            not isinstance(row, dict)
            or not {"task", "rubric", "split"} <= row.keys()
            or set(row) - {"task", "rubric", "split", "tier"}
        ):
            raise ValueError(f"Invalid manifest entry on line {index}.")
        if row["split"] not in DATASET_SPLITS or row.get("tier") not in (
            None,
            "hard",
            "medium",
            "easy",
        ):
            raise ValueError(f"Invalid split or difficulty on line {index}.")
        item = Example.load(
            path.parent / row["task"],
            path.parent / row["rubric"],
            split=row["split"],
            tier=row.get("tier"),
        )
        if item.name in result:
            raise ValueError(f"Duplicate task_id {item.name}.")
        result[item.name] = item
    if not result:
        raise ValueError("The manifest is empty.")
    return result
