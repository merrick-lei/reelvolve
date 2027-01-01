"""Scene authoring, visual inspection and reproducible delivery."""

import hashlib
import json
import shutil
import time
from pathlib import Path

from reelvolve.data.task import Task

from . import handoff as handoff_mod
from . import renderer as R
from .tools.session import (
    NO_PROGRESS_STEPS,
    PREVIEW_DEFAULT,
    PREVIEW_MAX,
    Session,
    ToolError,
    _jsonl,
    _read_jsonl,
    uniform_times,
)


class SceneSession(Session):
    tools = ("preview", "render_video", "view_frames", "budget", "deliver")

    def __init__(
        self, task: Task, work: Path, records: Path, gateway, scope: str, time_limit_s: float
    ):
        super().__init__(task, records, gateway, scope, time_limit_s)
        self.work = Path(work)
        self.settings = task.settings()
        self.store = self.records / "snapshots"
        self.store.mkdir(exist_ok=True)
        self.receipts = self.records / "receipts.jsonl"
        self.state.setdefault("verified", [])
        self.state.setdefault("drafts", [])
        self.state.setdefault("delivered", None)
        self.renders = self.work / "renders"
        self.renders.mkdir(exist_ok=True)
        self.state.setdefault("preview_count", 0)
        self._save()

    @property
    def fps(self) -> int:
        return self.settings["fps"]

    @property
    def frames(self) -> int:
        return self.settings["frames"]

    def seen_frames(self) -> set[int]:
        return {f for r in _read_jsonl(self.receipts) for f in r["frames"]}

    def _receipt(self, kind: str, snap_sha: str | None, frames: list[int], image: bytes) -> None:
        _jsonl(
            self.receipts,
            {
                "at": time.time(),
                "kind": kind,
                "snapshot": snap_sha,
                "frames": frames,
                "image_sha256": hashlib.sha256(image).hexdigest(),
            },
        )

    def _labels(self, times) -> list[str]:
        return [f"{t:.3f} s  (frame {R.frame_of(t, self.fps, self.frames)})" for t in times]

    def _times(self, times, frames) -> list[float]:
        if times is not None and frames is not None:
            raise ToolError("give either times or frames, not both")
        if frames is not None:
            if not isinstance(frames, list) or any(
                isinstance(f, bool) or not isinstance(f, int) or not 0 <= f < self.frames
                for f in frames
            ):
                raise ToolError(f"frames must be a list of integers 0 – {self.frames - 1}")
            times = [f / self.fps for f in frames]
        if times is None:
            raise ToolError("give 1–16 times or frame indices")
        if not isinstance(times, list) or not times:
            raise ToolError("times must be a non-empty list of seconds")
        if len(times) > PREVIEW_MAX:
            raise ToolError(f"at most {PREVIEW_MAX} times per call")
        return R.check_times(times, self.frames, self.fps)

    def tool_preview(self, times=None, frames=None, crop=None):
        times = self._times(times, frames)
        snap = R.snapshot(self.work, self.store)
        check = snap.sha256 not in self.state["verified"]
        pngs, info = R.render_frames(snap, self.settings, times, check_determinism=check)
        if check:
            self.state["verified"].append(snap.sha256)
        sheet = R.contact_sheet(pngs, self._labels(times), crop)
        idx = [R.frame_of(t, self.fps, self.frames) for t in times]
        existing = [
            int(p.name.split("-")[-1])
            for p in self.renders.glob("preview-*")
            if p.name.split("-")[-1].isdigit()
        ]
        number = max([self.state["preview_count"], *existing]) + 1
        self.state["preview_count"] = number
        self._save()
        target = self.renders / f"preview-{number:03d}"
        target.mkdir()
        for frame, png in zip(idx, pngs):
            (target / f"{frame:06d}.png").write_bytes(png)
        self._receipt("preview", snap.sha256, idx, sheet)
        self._progress(snap.sha256)
        self._save()
        text = {
            "rendered_times_s": [round(t, 4) for t in times],
            "frames": idx,
            "snapshot": snap.sha256[:12],
            "determinism_check": "passed" if check else "already passed for this source",
            "console_errors": info["console_errors"],
            "blocked_requests": info["blocked_requests"],
            "camera_at_first_time": info["camera_at_first_time"],
        }
        return {"text": json.dumps(text, ensure_ascii=False), "images": [sheet]}

    def tool_render_video(self, reason: str = ""):
        snap = R.snapshot(self.work, self.store)
        n = len(self.state["drafts"]) + 1
        out = self.records / "drafts" / f"{n:02d}"
        if out.exists():
            shutil.rmtree(out)
        t0 = time.time()
        meta = R.render_video(snap, self.settings, out)
        if snap.sha256 not in self.state["verified"]:
            self.state["verified"].append(snap.sha256)
        times = uniform_times(self.frames, self.fps, PREVIEW_DEFAULT)
        idx = [R.frame_of(t, self.fps, self.frames) for t in times]
        sheet = R.contact_sheet(R.video_frames(out / "proxy.mp4", idx), self._labels(times))
        shutil.copyfile(out / "proxy.mp4", self.renders / f"draft-{n:02d}.mp4")
        self._receipt("render_video", snap.sha256, idx, sheet)
        self.state["drafts"].append(
            {
                "n": n,
                "dir": str(out),
                "snapshot": snap.sha256,
                "snapshot_dir": str(snap.path),
                "reason": str(reason)[:300],
                "at": time.time(),
            }
        )
        self._progress(snap.sha256)
        self._save()
        text = {
            "draft": n,
            "snapshot": snap.sha256[:12],
            "render_seconds": round(time.time() - t0, 1),
            "video": meta["video"],
            "contact_sheet_times_s": [round(t, 4) for t in times],
            "note": "This complete video is saved; if the session closes early, the latest draft is delivered.",
        }
        return {"text": json.dumps(text, ensure_ascii=False), "images": [sheet]}

    def tool_view_frames(self, times=None, frames=None, crop=None):
        times = self._times(times, frames)
        if not self.state["drafts"]:
            raise ToolError("no complete video yet; call render_video first (or use preview)")
        idx = [R.frame_of(t, self.fps, self.frames) for t in times]
        latest = self.state["drafts"][-1]
        sheet = R.contact_sheet(
            R.video_frames(Path(latest["dir"]) / "proxy.mp4", idx), self._labels(times), crop
        )
        self._receipt("view_frames", latest["snapshot"], idx, sheet)
        return {"text": json.dumps({"draft": latest["n"], "frames": idx}), "images": [sheet]}

    def tool_budget(self):
        b = self.budget_text()
        b["drafts"] = [
            {"draft": d["n"], "snapshot": d["snapshot"][:12]} for d in self.state["drafts"]
        ]
        return {"text": json.dumps(b, ensure_ascii=False)}

    def tool_deliver(self):
        if self.state["delivered"]:
            return {"text": "already delivered", "finish": True}
        if not self.state["drafts"]:
            raise ToolError("nothing to deliver: call render_video first")
        latest = self.state["drafts"][-1]
        sha, _ = R.tree_hash(self.work)
        if sha != latest["snapshot"]:
            raise ToolError(
                "the source changed after the last render_video; render the final source again before "
                "delivering (or undo the changes)"
            )
        try:
            text = handoff_mod.read_text(self.work)
        except handoff_mod.HandoffError as e:
            raise ToolError(str(e)) from None
        check = self.records / "delivery-rerender"
        if check.exists():
            shutil.rmtree(check)
        snap = R.Snapshot(Path(latest["snapshot_dir"]), latest["snapshot"])
        meta = R.render_video(snap, self.settings, check)
        first = json.loads((Path(latest["dir"]) / "render.json").read_text())
        if meta["proxy_sha256"] != first["proxy_sha256"]:
            raise ToolError(
                "re-rendering the same source produced a different video; the scene is not "
                "reproducible. Remove time- or call-order-dependent state and render again."
            )
        self.state["delivered"] = {"draft": latest["n"], "at": time.time(), "handoff_text": text}
        self.end_stage("delivered")
        self._save()
        return {
            "text": "delivered: the proxy and handoff were accepted. The session is over.",
            "finish": True,
        }

    def _progress(self, sha: str | None = None) -> None:
        self.state["since_progress"] = 0
        self.state["reminded"] = False
        self.state["just_progressed"] = True
        if sha:
            self.state["progress_hash"] = sha

    def tool_tick(self, tool: str = ""):
        """Called by the worker after every tool observation. Progress = the scene source changed, or a
        preview / render_video / deliver succeeded. Everything else (reading, listing, searching, viewing
        existing frames, budget, failed renders) counts as a step without progress."""
        if self.elapsed() > self.time_limit_s:
            self.state["close_reason"] = "time_limit"
            self._save()
            return {"close": "time_limit"}
        sha, _ = R.tree_hash(self.work)
        if self.state["progress_hash"] is None:
            self.state["progress_hash"] = sha
        condense = self.condense_due()
        if self.state.pop("just_progressed", False):
            self._save()
            return condense
        if sha != self.state["progress_hash"]:
            self._progress(sha)
            self.state.pop("just_progressed", None)
            self._save()
            return condense
        self.state["since_progress"] += 1
        out = dict(condense)
        if self.state["since_progress"] >= NO_PROGRESS_STEPS:
            if not self.state["reminded"]:
                self.state["reminded"] = True
                self.state["since_progress"] = 0
                out = {
                    **condense,
                    "notice": (
                        "25 tool calls in a row have neither changed the scene source nor "
                        "rendered. If the next 25 calls do not "
                        "either, the session closes and the latest complete draft, if any, is delivered."
                    ),
                }
            else:
                out = {"close": "no_progress"}
                self.state["close_reason"] = "no_progress"
        self._save()
        return out

    def closing(self) -> dict:
        """Keep a verified delivery or, on an early close, the last complete draft."""
        self.end_stage("policy_return")
        if self.state["delivered"]:
            d = self.state["delivered"]
            draft = next(x for x in self.state["drafts"] if x["n"] == d["draft"])
            return {"delivery": "agent", "draft": draft, "handoff_text": d["handoff_text"]}
        if self.state["drafts"]:
            draft = self.state["drafts"][-1]
            hand = handoff_mod.read_text(self.work, closing=True)
            return {"delivery": "budget_handoff", "draft": draft, "handoff_text": hand}
        return {"delivery": "none", "draft": None, "handoff_text": None}
