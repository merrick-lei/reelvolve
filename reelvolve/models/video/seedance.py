"""Volcengine Ark video tasks and temporary file URLs for local proxies."""

import re
import time
from pathlib import Path

from reelvolve.config import VideoModel
from reelvolve.inference.request import REF_RE

KEY_ENV = "ARK_API_KEY"
CREATE = "/api/v3/contents/generations/tasks"
QUERY = CREATE + "/"
ID_FIELD = "id"
URL_FIELD = "video_url"
FILES = "/api/v3/files"


def origin(config: VideoModel) -> str:
    return "https://ark.cn-beijing.volces.com"


def check(config: VideoModel):
    sizes = {
        "doubao-seedance-2-5-260628": {"480p", "720p", "1080p", "4k"},
        "doubao-seedance-2-5-flash-261115": {"480p", "720p"},
        "doubao-seedance-2-6-261215": {"720p", "1080p", "4k"},
        "doubao-seedance-2-6-flash-261215": {"480p", "720p", "1080p"},
    }
    if re.fullmatch(r"ep-[A-Za-z0-9-]+", config.model):
        sizes[config.model] = {"480p", "720p", "1080p", "4k"}
    if config.model not in sizes:
        raise ValueError("Choose a supported Seedance 2.5 or 2.6 model ID or an Ark endpoint ID.")
    if config.resolution not in sizes[config.model]:
        raise ValueError(
            f"{config.model} requires one of " + ", ".join(sorted(sizes[config.model])) + "."
        )


def prompt(text: str) -> str:
    names = {"Image": "@图片", "Video": "@视频"}
    return REF_RE.sub(lambda match: names[match[1]] + match[2], text)


def task(response: dict) -> dict:
    return response


def upload_proxy(api, path: Path, receipt) -> str:
    """Resolve an agent file to a short-lived signed URL for video_url.url."""
    file_id = receipt.data.get("file_id")
    if not file_id:
        with path.open("rb") as source:
            uploaded = api.post(
                FILES,
                data={"purpose": "agent", "expire_at": str(int(time.time()) + 90000)},
                files={"file": ("proxy.mp4", source, "video/mp4")},
            )
        file_id = api.identifier(uploaded, "id")
        receipt.update(status="processing_file", file_id=file_id)

    while True:
        details = api.get(FILES + "/" + file_id)
        if details.get("id") != file_id:
            raise RuntimeError("Ark returned a different file ID.")
        status = details.get("status")
        if status == "active":
            url = details.get("download_url")
            if not isinstance(url, str) or not url.startswith("https://"):
                raise RuntimeError(
                    "Ark returned no usable download URL. Provide an HTTPS or asset:// proxy in the request."
                )
            return url
        if status != "processing":
            raise RuntimeError(
                "Ark could not prepare the uploaded proxy. No video task was submitted."
            )
        api.wait(2)
