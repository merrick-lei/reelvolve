"""Validate references in the ordered attachment list."""

import re
from dataclasses import dataclass
from pathlib import Path

from reelvolve.data.task import PROXY_SIZE

RATIOS = tuple(PROXY_SIZE)
TEXT_LIMIT = 7000
MAX_IMAGES, MAX_VIDEOS, MAX_FILES = 9, 1, 10
REF_RE = re.compile(r"\[@(Image|Video)(\d+)\]")


class RequestInvalid(ValueError):
    """The instruction and its attachments cannot be sent together."""


@dataclass
class Asset:
    kind: str  # 'image' | 'video'
    path: Path | str
    duration: float = 0.0


def validate(text: str, assets: list[Asset], duration: int, ratio: str) -> None:
    if not isinstance(text, str) or not text.strip():
        raise RequestInvalid("the instruction text is empty")
    if len(text) > TEXT_LIMIT:
        raise RequestInvalid(
            f"the instruction has {len(text)} characters; the program limit is {TEXT_LIMIT} "
            f"({len(text) - TEXT_LIMIT} over). Compress it and submit again."
        )
    if type(duration) is not int or not 5 <= duration <= 15:
        raise RequestInvalid("duration must be an integer from 5–15 s")
    if not isinstance(ratio, str) or ratio not in RATIOS:
        raise RequestInvalid(f"ratio must be one of {RATIOS}")
    images = [a for a in assets if a.kind == "image"]
    videos = [a for a in assets if a.kind == "video"]
    if len(images) > MAX_IMAGES or len(videos) > MAX_VIDEOS or len(assets) > MAX_FILES:
        raise RequestInvalid(f"at most {MAX_IMAGES} images, {MAX_VIDEOS} videos, {MAX_FILES} files")
    if any(not 2 <= v.duration <= 15 for v in videos) or sum(v.duration for v in videos) > 15:
        raise RequestInvalid("each reference video must be 2–15 s and 15 s in total")
    for kind, n in REF_RE.findall(text):
        pool = images if kind == "Image" else videos
        if not 1 <= int(n) <= len(pool):
            raise RequestInvalid(
                f"[@{kind}{n}] is referenced but only {len(pool)} {kind.lower()}(s) are attached"
            )
