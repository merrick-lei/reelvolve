"""Select conditioning inputs and record the generation request."""

import json
import time
from pathlib import Path

from reelvolve.data.task import Task

from . import renderer as R
from . import request
from .tools.session import PREVIEW_MAX, Session, ToolError

VIDEO_IMAGE_LIMIT = 64


def build_assets(
    references, images, *, proxy_path: Path | None = None, proxy_duration: float | None = None
) -> list[request.Asset]:
    """Build the ordered list of video conditioning inputs."""
    n = len(references)
    if (
        not isinstance(images, list)
        or any(isinstance(i, bool) or not isinstance(i, int) or not 1 <= i <= n for i in images)
        or len(set(images)) != len(images)
    ):
        raise ToolError(f"images must be a list of distinct reference numbers 1 – {n}")
    assets = []
    if proxy_path is not None:
        if proxy_duration is None:
            raise ToolError("proxy duration is required when attaching a proxy video")
        assets.append(request.Asset("video", Path(proxy_path), float(proxy_duration)))
    assets += [request.Asset("image", Path(references[i - 1])) for i in images]
    return assets


class VideoSession(Session):
    tools = ("view_proxy", "read_source", "budget", "submit")

    def __init__(
        self,
        task: Task,
        artifact: dict,
        records: Path,
        gateway,
        scope: str,
        time_limit_s: float,
        *,
        require_pair: bool = False,
    ):
        super().__init__(task, records, gateway, scope, time_limit_s)
        self.artifact = artifact
        self.require_pair = require_pair
        self.plan_path = self.records / "plan.json"

    def _proxy(self) -> Path:
        if not self.artifact.get("proxy"):
            raise ToolError("there is no proxy video for this task")
        return Path(self.artifact["proxy"])

    def tool_view_proxy(self, times=None, frames=None, crop=None):
        s = self.artifact["settings"]
        fps, n = s["fps"], s["frames"]
        if times is not None and frames is not None:
            raise ToolError("give either times or frames, not both")
        if times is None and frames is None:
            raise ToolError("give 1–16 times or frame indices")
        if frames is None:
            if not isinstance(times, list) or not 1 <= len(times) <= PREVIEW_MAX:
                raise ToolError("give 1–16 times or frame indices")
            times = R.check_times(times, n, fps)
            frames = [R.frame_of(t, fps, n) for t in times]
        if (
            not isinstance(frames, list)
            or not frames
            or len(frames) > PREVIEW_MAX
            or any(isinstance(f, bool) or not isinstance(f, int) or not 0 <= f < n for f in frames)
        ):
            raise ToolError(f"1 – {PREVIEW_MAX} frames, each 0 – {n - 1}")
        if self.state["images_sent"] + 1 > VIDEO_IMAGE_LIMIT:
            raise ToolError(
                f"image limit reached ({VIDEO_IMAGE_LIMIT}); write and submit the request"
            )
        sheet = R.contact_sheet(
            R.video_frames(self._proxy(), frames),
            [f"{f / fps:.3f} s (frame {f})" for f in frames],
            crop,
        )
        return {"text": json.dumps({"frames": frames}), "images": [sheet]}

    def tool_read_source(self, path: str | None = None, offset: int = 0):
        src = self.artifact.get("source")
        if not src:
            raise ToolError("there is no scene source for this task")
        root = Path(src)
        files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        if not path:
            return {"text": json.dumps({"files": files})}
        if path not in files:
            raise ToolError(f"{path} is not in the source; files: {files[:50]}")
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        chunk = text[int(offset) : int(offset) + 40_000]
        more = int(offset) + len(chunk) < len(text)
        return {
            "text": chunk
            + (
                f"\n\n[... {len(text) - int(offset) - len(chunk)} more characters; "
                f"call again with offset={int(offset) + len(chunk)}]"
                if more
                else ""
            )
        }

    def char_budget(self) -> dict:
        return {
            "h3_text_limit_chars": request.TEXT_LIMIT,
            "original_prompt_chars": len(self.task.prompt),
            "left_if_original_is_appended": request.TEXT_LIMIT - len(self.task.prompt) - 2,
        }

    def tool_budget(self):
        b = self.budget_text()
        b.pop("steps_since_progress", None)
        b.pop("no_progress_limit", None)
        b["images"] = {"sent": self.state["images_sent"], "limit": VIDEO_IMAGE_LIMIT}
        b["instruction_text"] = self.char_budget()
        return {"text": json.dumps(b, ensure_ascii=False)}

    def _assets(self, use_proxy: bool, images) -> list[request.Asset]:
        if use_proxy:
            s = self.artifact["settings"]
            return build_assets(
                self.task.references,
                images,
                proxy_path=self._proxy(),
                proxy_duration=s["frames"] / s["fps"],
            )
        return build_assets(self.task.references, images)

    def tool_submit(self, text: str, use_proxy: bool, images: list):
        if self.plan_path.exists():
            raise ToolError("a request was already submitted")
        if not isinstance(use_proxy, bool):
            raise ToolError("use_proxy must be a boolean")
        if self.require_pair and (
            not use_proxy or not isinstance(images, list) or len(images) != 1
        ):
            raise ToolError("This backend requires the proxy and exactly one reference image.")
        assets = self._assets(use_proxy, images)
        try:
            request.validate(text, assets, self.task.duration, self.task.ratio)
        except request.RequestInvalid as e:
            raise ToolError(f"{e} Nothing was sent; fix the request and submit again.") from None
        if use_proxy and "[@Video1]" not in text:
            raise ToolError("the proxy is attached but the text never refers to [@Video1]")
        plan = {
            "route": "reference" if assets else "text",
            "kind": "agent",
            "text": text,
            "use_proxy": bool(use_proxy),
            "images": images,
            "text_chars": len(text),
            "original_appended": self.task.prompt in text,
            "at": time.time(),
        }
        self.plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        self.end_stage("submitted")
        return {
            "text": json.dumps(
                {
                    "accepted": True,
                    "text_chars": len(text),
                    "attachments": (["[@Video1] proxy"] if use_proxy else [])
                    + [f"[@Image{k}] = reference {i}" for k, i in enumerate(images, 1)],
                }
            ),
            "finish": True,
        }

    def tool_fallback(self, reason: str = ""):
        """F's policy asks for the fixed fallback: original text and original images in order, no proxy."""
        if self.plan_path.exists():
            return {"text": "a request already exists"}
        if self.require_pair:
            raise ToolError("The video backend cannot use a prompt-only fallback.")
        n = len(self.task.references)
        assets = self._assets(False, list(range(1, n + 1)))
        try:
            request.validate(self.task.prompt, assets, self.task.duration, self.task.ratio)
        except request.RequestInvalid as e:
            raise ToolError(f"fallback impossible: {e}") from None
        plan = {
            "route": "reference" if n else "text",
            "kind": "fallback",
            "reason": str(reason)[:500],
            "text": self.task.prompt,
            "use_proxy": False,
            "images": list(range(1, n + 1)),
            "text_chars": len(self.task.prompt),
            "original_appended": True,
            "at": time.time(),
        }
        self.plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        self.end_stage("submitted")
        return {"text": "fallback request recorded"}

    def tool_tick(self, tool: str = ""):
        if self.elapsed() > self.time_limit_s:
            self.end_stage("time_limit")
            return {"close": "time_limit"}
        return {}
