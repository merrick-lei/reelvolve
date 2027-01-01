"""MiniMax H3 video generation, using the V2 task protocol."""

import re

from reelvolve.config import VideoModel
from reelvolve.inference.request import REF_RE

KEY_ENV = "MINIMAX_API_KEY"
CREATE = "/v2/video_generation"
QUERY = "/v2/query/video_generation/"
ID_FIELD = "task_id"
URL_FIELD = "url"


def origin(config: VideoModel) -> str:
    return "https://api.minimax.cn" if config.minimax_region == "cn" else "https://api.minimax.io"


def check(config: VideoModel):
    sizes = {
        "MiniMax-H3": {"768P", "2K"},
        "MiniMax-H3-Highspeed": {"480P", "768P"},
        "MiniMax-H3-Lite": {"480P", "768P"},
        "MiniMax-H3-Max": {"480P", "768P"},
    }
    if config.minimax_region == "global":
        sizes["MiniMax-H3"].add("480P")
        sizes["MiniMax-H3-Max"].add("1080P")
    if config.model not in sizes:
        raise ValueError("Choose one of the supported H3 models: " + ", ".join(sizes))
    if config.resolution not in sizes[config.model]:
        raise ValueError(
            f"{config.model} in {config.minimax_region} requires one of "
            + ", ".join(sorted(sizes[config.model]))
            + "."
        )


def prompt(text: str) -> str:
    """Refer to the ordered inputs in natural language."""
    chinese = bool(re.search(r"[\u4e00-\u9fff]", text))
    names = (
        {"Image": "图", "Video": "视频"}
        if chinese
        else {"Image": "reference image ", "Video": "reference video "}
    )
    result = REF_RE.sub(lambda match: names[match[1]] + match[2], text)
    if len(result) > 7000:
        raise ValueError("The MiniMax prompt exceeds 7,000 characters after labeling references.")
    return result


def task(response: dict) -> dict:
    return response.get("task", response)
