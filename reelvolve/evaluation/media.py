"""Media probes, timestamp anchors and reference previews."""

from __future__ import annotations

import io
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PIL import Image as PILImage

from .config import FPS_SAMPLE, JPEG_QUALITY, REF_LONG_EDGE


@dataclass(frozen=True)
class Image:
    jpeg: bytes
    width: int
    height: int


def ffmpeg() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@dataclass(frozen=True)
class Probe:
    frames: int
    fps: float
    width: int
    height: int

    @property
    def duration(self) -> float:
        return self.frames / self.fps


def probe(path: Path) -> Probe:
    import imageio_ffmpeg

    nframes, _ = imageio_ffmpeg.count_frames_and_secs(str(path))
    info = subprocess.run(
        [ffmpeg(), "-hide_banner", "-i", str(path)],
        check=False,
        timeout=60,
        capture_output=True,
        text=True,
    ).stderr
    video = next((line for line in info.splitlines() if "Video:" in line), None)
    if (
        not video
        or not re.search(r"([\d.]+) fps", video)
        or not re.search(r"\b(\d{2,5})x(\d{2,5})\b", video)
    ):
        raise ValueError("Expected a video stream with known dimensions and frame rate.")
    fps = float(re.search(r"([\d.]+) fps", video).group(1))
    w, h = map(int, re.search(r"\b(\d{2,5})x(\d{2,5})\b", video).groups())
    return Probe(nframes, fps, w, h)


@dataclass
class Frame:
    label: str
    index: int  # index in the (possibly transformed) video
    time: float
    image: Image


def sample_points(frames: int, fps: float) -> list[tuple[str, int, float]]:
    """Midpoint of every 0.5 s interval plus the first and last frame, labelled F01, F02, ... in time order."""
    last = (frames - 1) / fps
    step = 1.0 / FPS_SAMPLE
    times = [0.0]
    k = 0
    while (t := (k + 0.5) * step) < last:
        times.append(t)
        k += 1
    times.append(last)
    seen, out = set(), []
    for t in times:
        i = min(frames - 1, max(0, round(t * fps)))
        if i not in seen:
            seen.add(i)
            out.append(i)
    return [(f"F{n:02d}", i, i / fps) for n, i in enumerate(out, 1)]


def _encode(img: PILImage.Image, long_edge: int) -> Image:
    img = img.convert("RGB")
    if max(img.size) > long_edge:
        scale = long_edge / max(img.size)
        img = img.resize((round(img.width * scale), round(img.height * scale)), PILImage.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPEG_QUALITY)
    return Image(buf.getvalue(), img.width, img.height)


def reference_image(path: Path) -> Image:
    with PILImage.open(path) as img:
        return _encode(img, REF_LONG_EDGE)
