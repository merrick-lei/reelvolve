"""Execute a saved video request independently from the scene and planning agents."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import imageio_ffmpeg
from PIL import Image

from reelvolve.config import VideoModel
from reelvolve.inference.request import Asset, RequestInvalid, validate


@dataclass(frozen=True)
class Request:
    prompt: str
    duration: int
    ratio: str
    proxy: Path | str | None
    images: tuple[Path | str, ...]

    @classmethod
    def load(cls, path: Path, *, backend: str = "http"):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or set(raw) != {
            "prompt",
            "duration_seconds",
            "aspect_ratio",
            "proxy",
            "images",
        }:
            raise RequestInvalid("Expected a Reelvolve request.json file.")
        root = path.resolve().parent

        def attachment(name):
            if isinstance(name, str) and "://" in name:
                from .media import check_remote

                check_remote(name, backend)
                return name
            if not isinstance(name, str) or Path(name).is_absolute():
                raise RequestInvalid("Attachments must have relative paths.")
            asset = (root / name).resolve(strict=True)
            if not asset.is_relative_to(root) or not asset.is_file():
                raise RequestInvalid("Attachments must be files inside the request directory.")
            return asset

        if type(raw["duration_seconds"]) is not int or not isinstance(raw["images"], list):
            raise RequestInvalid("Expected an integer duration and an ordered list of images.")
        request = cls(
            raw["prompt"],
            raw["duration_seconds"],
            raw["aspect_ratio"],
            attachment(raw["proxy"]) if raw["proxy"] is not None else None,
            tuple(attachment(p) for p in raw["images"]),
        )
        request.check()
        return request

    def check(self):
        assets = [Asset("image", p) for p in self.images]
        if not isinstance(self.prompt, str):
            raise RequestInvalid("Expected a text prompt.")
        if self.proxy is not None:
            assets.append(Asset("video", self.proxy, self.duration))
            if "[@Video1]" not in self.prompt:
                raise RequestInvalid("Reference the attached proxy as [@Video1].")
            if isinstance(self.proxy, Path) and (
                self.proxy.suffix.lower() != ".mp4" or not is_mp4(self.proxy)
            ):
                raise RequestInvalid("Expected an MP4 proxy.")
        validate(self.prompt, assets, self.duration, self.ratio)
        for path in self.images:
            if isinstance(path, str):
                continue
            with Image.open(path) as image:
                if image.format not in {"PNG", "WEBP", "JPEG"}:
                    raise RequestInvalid("Unsupported reference image.")
                image.verify()


def is_mp4(path: Path):
    with path.open("rb") as f:
        return f.read(12)[4:8] == b"ftyp"


def load_request(path: Path, config: VideoModel):
    request = Request.load(path, backend=config.backend)
    config.check_inputs(request.duration, request.ratio, request.images)
    if config.uses_cvm:
        from .cvm import check_proxy

        if request.proxy is None or len(request.images) != 1:
            raise RequestInvalid("CVM requires a proxy and exactly one selected image.")
        check_proxy(request.proxy, request.duration)
    return request


def check_request(path: Path, config: VideoModel) -> Request:
    """Validate a plan locally, including backend media limits, without any credential."""
    request = load_request(path, config)
    if config.official:
        from .media import prepare

        prepare(request, config)
    return request


def generate(path: Path, config: VideoModel, output: Path):
    config.check()
    request = load_request(path, config)
    if output.suffix.lower() != ".mp4":
        raise ValueError("Choose an .mp4 output file.")
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        video = Path(tmp) / "video.mp4"
        task_id = None
        if config.official:
            from . import official

            task_id = official.render(request, config, video, output.with_suffix(".task.json"))
        else:
            if config.backend == "cvm":
                from .cvm import render
            else:
                from .http import render
            render(request, config, video)
        if not is_mp4(video) or not imageio_ffmpeg.count_frames_and_secs(str(video))[0]:
            raise RuntimeError("The backend did not return a decodable MP4.")
        if config.uses_cvm and config.backend == "http":
            from .cvm import check_output

            check_output(video, request.duration)
        try:
            output.hardlink_to(video)
        except FileExistsError:
            raise
        except OSError:
            with output.open("xb") as destination, video.open("rb") as source:
                shutil.copyfileobj(source, destination)
    return task_id
