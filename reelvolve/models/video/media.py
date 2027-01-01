"""Turn a portable generation request into ordered provider-specific inputs."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from reelvolve.config import VideoModel
from reelvolve.inference.renderer import video_info
from reelvolve.inference.request import RequestInvalid

from . import Request, minimax, seedance

MAX_BODY = 64_000_000


def is_https(url) -> bool:
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    try:
        parsed = urlsplit(url)
        return bool(
            parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
            and not any(ch.isspace() for ch in url)
        )
    except ValueError:
        return False


def check_remote(value: str, backend: str):
    if backend == "seedance" and re.fullmatch(r"asset://[A-Za-z0-9_-]+", value):
        return
    if backend in {"minimax", "seedance"} and is_https(value):
        return
    raise RequestInvalid(
        "Use a relative file, an HTTPS media URL for an official API, or an Ark asset:// ID for Seedance."
    )


def _dimensions(config, width, height):
    lo, hi = (256, 5760) if config.backend == "minimax" else (300, 6000)
    if (
        not width
        or not height
        or not lo <= min(width, height)
        or max(width, height) > hi
        or not 0.4 <= width / height <= 2.5
    ):
        raise RequestInvalid(
            f"{config.backend} requires sides of {lo}–{hi} px and an aspect ratio of 0.4–2.5."
        )


def _image_url(source, config):
    if isinstance(source, str):
        check_remote(source, config.backend)
        return source
    size = source.stat().st_size
    if size > 30_000_000 or (config.backend == "seedance" and size == 30_000_000):
        raise RequestInvalid("Reference images must be smaller than 30 MB.")
    with Image.open(source) as image:
        _dimensions(config, *image.size)
        kind = image.format.lower()
    return _data_uri(source, "image/" + kind)


def _data_uri(path: Path, mime: str):
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _check_video(source: Path, config: VideoModel):
    ark = config.backend == "seedance"
    if source.stat().st_size > (200 if ark else 50) * 1_000_000:
        raise RequestInvalid("The proxy exceeds the provider's file size limit.")
    info = video_info(source)
    width, height = info["width"], info["height"]
    _dimensions(config, width, height)
    if ark and not 407696 <= width * height <= 8847360:
        raise RequestInvalid("The proxy is outside the Seedance input pixel range.")
    fps = info["fps"]
    if info["codec"] not in {"h264", "hevc"} or not fps or not (24 if ark else 23.976) <= fps <= 60:
        raise RequestInvalid("Use an H.264 or HEVC proxy at 24–60 fps.")
    if not 2 <= info["frames"] / fps <= (30 if ark else 15):
        raise RequestInvalid("The proxy duration is outside the provider's accepted range.")


def _part(kind, url):
    field = f"{kind}_url"
    return {"type": field, field: {"url": url}, "role": f"reference_{kind}"}


def prepare(request: Request, config: VideoModel):
    """Validate before network access. Local Ark videos are staged just before submission."""
    config.check_options()
    ark = config.backend == "seedance"
    label = seedance.prompt if ark else minimax.prompt
    parts = [{"type": "text", "text": label(request.prompt)}]
    size = 0
    for image in request.images:
        url = _image_url(image, config)
        size += len(url)
        if size > MAX_BODY:
            raise RequestInvalid("Inline images exceed 64 MB. Use HTTPS references.")
        parts.append(_part("image", url))
    if request.proxy:
        if isinstance(request.proxy, str):
            check_remote(request.proxy, config.backend)
            url = request.proxy
        else:
            _check_video(request.proxy, config)
            url = None if ark else _data_uri(request.proxy, "video/mp4")
        parts.append(_part("video", url))

    payload = {
        "model": config.model,
        "content": parts,
        "duration": request.duration,
        "ratio": request.ratio,
        "resolution": config.resolution,
        "generate_audio": config.generate_audio,
    }
    if ark and len(parts) > 1:
        payload["omni_reference_task_type"] = "reference"
    encode(payload)
    return payload


def encode(payload: dict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(body) > MAX_BODY:
        raise RequestInvalid(
            "The encoded request exceeds 64 MB. Use HTTPS references in request.json."
        )
    return body


def fingerprint(request: Request, config: VideoModel) -> str:
    def digest(value):
        if isinstance(value, Path):
            with value.open("rb") as source:
                return hashlib.file_digest(source, "sha256").hexdigest()
        return value

    identity = [
        config.backend,
        config.minimax_region if config.backend == "minimax" else None,
        config.model,
        config.resolution,
        config.generate_audio,
        request.prompt,
        request.duration,
        request.ratio,
        digest(request.proxy),
        [digest(p) for p in request.images],
    ]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
