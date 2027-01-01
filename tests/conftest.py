"""Small, temporary inputs for offline media and multi-task checks."""

import json

import pytest
from PIL import Image, ImageDraw

from reelvolve.data.dataset import load_dataset


@pytest.fixture
def reference_image(tmp_path):
    path = tmp_path / "square.png"
    image = Image.new("RGB", (512, 512), "white")
    ImageDraw.Draw(image).rectangle((128, 128, 383, 383), fill="blue")
    image.save(path)
    return path


@pytest.fixture
def task_manifest(tmp_path, reference_image):
    rows = []
    for i, direction in enumerate(("left", "right", "up", "down", "diagonally")):
        name = f"case_{i}"
        criteria = [
            ("c1", "action", f"Move the blue square {direction}"),
            ("c2", "state_change", "The square comes to a stop"),
            ("s1", "framing", "Keep the whole square visible"),
            ("s2", "shot_structure", "Use one continuous shot"),
        ]
        prompt = ". ".join(text for _, _, text in criteria) + "."
        task = {
            "prompt": prompt,
            "duration_seconds": 5,
            "aspect_ratio": "16:9",
            "reference_images": [reference_image.name],
        }
        rubric = {
            "task_id": name,
            "summary": prompt,
            "shot_plan": [],
            "references": [
                {
                    "index": 1,
                    "role": "prop",
                    "entity": "Square",
                    "key_features": ["Blue fill", "Square outline"],
                    "must_appear": True,
                    "source_spans": ["blue square"],
                    "note": "",
                }
            ],
            "items": [
                {
                    "id": key,
                    "priority": "core" if key.startswith("c") else "standard",
                    "category": category,
                    "text": text,
                    "scope": "Entire shot",
                    "visual": True,
                    "source_spans": [text],
                }
                for key, category, text in criteria
            ],
            "notes": [],
        }
        row = {"task": f"{name}.json", "rubric": f"{name}-rubric.json", "split": "selection"}
        if i < 3:
            row.update(split="development", tier=("medium", "hard", "easy")[i])
        for key, data in (("task", task), ("rubric", rubric)):
            (tmp_path / row[key]).write_text(json.dumps(data), encoding="utf-8")
        rows.append(json.dumps(row))
    path = tmp_path / "manifest.jsonl"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def sample_example(task_manifest):
    return load_dataset(task_manifest)["case_0"]
