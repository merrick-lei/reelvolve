"""Multipart client for a synchronous video generation endpoint."""

import json
from contextlib import ExitStack
from pathlib import Path

import httpx
from PIL import Image

from reelvolve.config import VideoModel, env_value

from . import Request

GPU_BUSY_MESSAGE = "The GPU is busy."


class GPUBusy(RuntimeError):
    """The self-hosted H3 service rejected the request before accepting a job."""


def render(request: Request, config: VideoModel, output: Path):
    key = env_value("REELVOLVE_VIDEO_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    headers["Accept"] = "video/mp4"
    metadata = {
        "model": config.model,
        "resolution": config.resolution,
        "prompt": request.prompt,
        "duration_seconds": request.duration,
        "aspect_ratio": request.ratio,
        "image_count": len(request.images),
        "use_proxy": request.proxy is not None,
    }

    with ExitStack() as files:
        parts = [("request", (None, json.dumps(metadata, ensure_ascii=False), "application/json"))]
        for i, path in enumerate(request.images, 1):
            with Image.open(path) as image:
                kind = image.format.lower()
            parts.append(
                (
                    "image",
                    (f"image-{i}.{kind}", files.enter_context(path.open("rb")), f"image/{kind}"),
                )
            )
        if request.proxy:
            parts.append(
                ("proxy", ("proxy.mp4", files.enter_context(request.proxy.open("rb")), "video/mp4"))
            )
        try:
            with httpx.stream(
                "POST",
                config.endpoint,
                headers=headers,
                files=parts,
                trust_env=False,
                timeout=config.timeout_seconds,
            ) as response:
                if (
                    config.uses_cvm
                    and response.status_code == 409
                    and response.read() == GPU_BUSY_MESSAGE.encode()
                ):
                    raise GPUBusy(
                        f"HTTP 409. {GPU_BUSY_MESSAGE} No job was accepted. Retry when free."
                    )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"Video endpoint returned HTTP {response.status_code}. Verify the request before resubmitting."
                    )
                if response.headers.get("Content-Type", "").split(";")[0].strip() != "video/mp4":
                    raise RuntimeError(
                        "Expected video/mp4 from the video endpoint. Check the adapter contract."
                    )
                with output.open("xb") as dst:
                    for chunk in response.iter_bytes():
                        dst.write(chunk)
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Video transport failed ({type(exc).__name__}). Submission state unknown. Check your service before retrying."
            ) from None
