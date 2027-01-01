"""One video task with ordered image references."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

FPS = 24
PROXY_SIZE = {
    "21:9": (1120, 480),
    "16:9": (960, 544),
    "4:3": (832, 640),
    "1:1": (736, 736),
    "3:4": (672, 896),
    "9:16": (544, 960),
}


@dataclass(frozen=True)
class Task:
    prompt: str
    duration: int
    ratio: str
    references: tuple[Path, ...] = ()

    def __post_init__(self):
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("A nonempty prompt is required.")
        if type(self.duration) is not int or not 5 <= self.duration <= 15:
            raise ValueError("duration_seconds must be an integer between 5 and 15.")
        if not isinstance(self.ratio, str) or self.ratio not in PROXY_SIZE:
            raise ValueError(f"Choose an aspect_ratio from {', '.join(PROXY_SIZE)}.")
        if len(self.references) > 9:
            raise ValueError("Attach at most nine reference images.")
        for ref in self.references:
            with Image.open(ref) as image:
                if image.format not in {"JPEG", "PNG", "WEBP"}:
                    raise ValueError(f"Expected a JPEG, PNG or WebP image: {ref.name}")
                image.verify()

    @classmethod
    def load(cls, path: Path) -> Task:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or set(raw) - {
            "prompt",
            "duration_seconds",
            "aspect_ratio",
            "reference_images",
        }:
            raise ValueError(
                "Expected a task object with prompt, duration_seconds, aspect_ratio and optional reference_images."
            )
        refs = raw.get("reference_images", [])
        if not isinstance(refs, list) or not all(isinstance(item, str) for item in refs):
            raise ValueError("reference_images must be a list of local image paths.")
        return cls(
            raw.get("prompt"),
            raw.get("duration_seconds"),
            raw.get("aspect_ratio"),
            tuple((path.parent / item).resolve(strict=True) for item in refs),
        )

    @property
    def size(self):
        return PROXY_SIZE[self.ratio]

    @property
    def frames(self):
        return self.duration * FPS

    def settings(self):
        w, h = self.size
        return {"width": w, "height": h, "fps": FPS, "frames": self.frames}

    def public(self):
        return {
            "prompt": self.prompt,
            "duration_seconds": self.duration,
            "aspect_ratio": self.ratio,
            "reference_images": [
                f"refs/{i:02d}{p.suffix.lower()}" for i, p in enumerate(self.references, 1)
            ],
        }
