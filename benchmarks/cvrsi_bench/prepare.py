"""Build a portable manifest from a task table, split assignment and per-task rubrics."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from reelvolve.data.dataset import DATASET_SPLITS, load_dataset
from reelvolve.data.task import PROXY_SIZE
from reelvolve.runtime.workspace import write_json


def ratio(row):
    if "aspect_ratio" in row:
        return row["aspect_ratio"]
    width, height = row["target_resolution"]

    def distance(label):
        w, h = map(int, label.split(":"))
        return abs(math.log(width / height) - math.log(w / h))

    return min(PROXY_SIZE, key=distance)


def prepare(table: Path, assignments: Path, rubrics: Path, output: Path):
    if output.exists():
        raise FileExistsError(output)
    tasks = {}
    for line in table.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item["id"] in tasks:
            raise ValueError("Duplicate task ID.")
        tasks[item["id"]] = item
    split = json.loads(assignments.read_text(encoding="utf-8"))
    state = split.get("tier_state", {})
    manifest = []
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "bundle"
        (root / "tasks").mkdir(parents=True)
        for part in DATASET_SPLITS:
            entries = (
                split.get("dev_pool", split.get("dev", split.get("development")))
                if part == "development"
                else split.get(part)
            )
            if not entries:
                raise ValueError(f"Missing split {part}.")
            for row in entries:
                name = row["id"] if isinstance(row, dict) else row
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", name) or name not in tasks:
                    raise ValueError(f"Invalid or absent task ID {name}.")
                item = tasks[name]
                refs = []
                for ref in sorted(item.get("references", []), key=lambda r: r["index"]):
                    image = (table.parent / ref["file"]).resolve(strict=True)
                    if (
                        ref.get("sha256")
                        and hashlib.sha256(image.read_bytes()).hexdigest() != ref["sha256"]
                    ):
                        raise ValueError(f"A reference image for {name} has changed.")
                    refs.append(os.path.relpath(image, output / "tasks"))
                task = f"tasks/{name}.json"
                write_json(
                    root / task,
                    {
                        "prompt": item["prompt"],
                        "aspect_ratio": ratio(item),
                        "duration_seconds": item.get("duration_seconds", item.get("duration_sec")),
                        "reference_images": refs,
                    },
                )
                record = {
                    "task": task,
                    "rubric": os.path.relpath(
                        (rubrics / f"{name}.json").resolve(strict=True), output
                    ),
                    "split": part,
                }
                if part == "development" and state.get("tiers"):
                    record["tier"] = state["tiers"][name]
                manifest.append(record)
        (root / "tasks.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in manifest), encoding="utf-8"
        )
        if state.get("tiers"):
            settings = {
                k: state[k]
                for k in (
                    "seed",
                    "quota",
                    "spatial_ids",
                    "spatial_quota_schedule",
                    "spatial_tier_quota",
                    "spatial_cooldown_rounds",
                )
                if k in state
            }
            write_json(root / "sampling.json", settings)
        root.rename(output)
    return load_dataset(output / "tasks.jsonl")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("tasks", "split", "rubrics", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    examples = prepare(args.tasks, args.split, args.rubrics, args.output)
    print(f"Validated {len(examples)} examples in {args.output}.")
