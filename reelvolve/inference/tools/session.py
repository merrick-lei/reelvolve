"""Controller-side tools shared by the two inference stages."""

import base64
import json
import threading
import time
from pathlib import Path

from reelvolve.data.task import Task

from .. import renderer as R

NO_PROGRESS_STEPS = 25
PREVIEW_DEFAULT = 12
PREVIEW_MAX = 16


class ToolError(Exception):
    """Invalid action. The agent may retry with different arguments."""


def uniform_times(frames: int, fps: int, n: int) -> list[float]:
    n = max(1, min(n, frames))
    return [round((frames - 1) * k / max(1, n - 1)) / fps for k in range(n)]


def _jsonl(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


class Session:
    """Persistent tool history, progress checks and per-stage limits."""

    tools: tuple[str, ...] = ()

    def __init__(self, task: Task, records: Path, gateway, scope: str, time_limit_s: float):
        self.task, self.records, self.gateway, self.scope = task, Path(records), gateway, scope
        self.records.mkdir(parents=True, exist_ok=True)
        self.journal = self.records / "tools.jsonl"
        self.time_limit_s = time_limit_s
        self._tool_lock = threading.RLock()
        state = self.records / "session-state.json"
        self._state_path = state
        self.state = {
            "started_at": time.time(),
            "images_sent": 0,
            "since_progress": 0,
            "reminded": False,
            "progress_hash": None,
        }
        self._save()

    def _save(self) -> None:
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, default=str), encoding="utf-8")
        tmp.replace(self._state_path)

    def elapsed(self) -> float:
        return time.time() - self.state["started_at"]

    def end_stage(self, reason):
        self.state.setdefault("close_reason", reason)
        self._save()

    def stage_status(self, *, admit_model=True):
        if self.elapsed() >= self.time_limit_s:
            self.end_stage("time_limit")
        elif admit_model and self.gateway.exhausted:
            self.end_stage("model_budget")
        reason = self.state.get("close_reason")
        return {"ended": bool(reason), "reason": reason}

    def call(self, name, args):
        with self._tool_lock:
            if name == "_stage_status":
                return {"ok": True, **self.stage_status()}
            if name == "_truncation_status":
                return {"ok": True, **self.gateway.truncation}
            if name == "_truncation_notice":
                return {"ok": True, "notice": self.truncation_notice()}
            return self._call(name, args)

    def truncation_status(self):
        return self.gateway.truncation

    def truncation_notice(self) -> str | None:
        st = self.truncation_status()
        key = st.get("last_call_key")
        if not st.get("last_truncated") or not key:
            return None
        if self.state.get("truncation_noticed_key") == key:
            return None
        self.state["truncation_noticed_key"] = key
        self._save()
        reason = st.get("last_truncation_reason") or "max_tokens"
        return (
            f"Your previous model response hit the output token ceiling ({reason}) and was truncated. "
            "Keep reasoning concise, check whether any tool call or edited file was cut off, and split large outputs into smaller steps."
        )

    def _call(self, name: str, args: dict) -> dict:
        t0 = time.time()
        self.state["last_active"] = t0
        if (
            name not in self.tools
            and name != "tick"
            and not (name == "fallback" and self.scope == "f_video")
        ):
            return {"ok": False, "error": f"Unknown tool {name}"}
        try:
            state = self.stage_status(admit_model=False)
            if state["ended"]:
                if name == "tick":
                    return {"ok": True, "close": state["reason"]}
                allowed = ("budget", "fallback") if self.scope == "f_video" else ("budget",)
                if name not in allowed:
                    raise ToolError("this stage has ended: " + state["reason"])
            out = getattr(self, "tool_" + name)(**(args or {}))
            status = "ok"
        except ToolError as e:
            out, status = {"error": str(e)}, "error"
        except R.RenderError as e:
            out, status = {"error": str(e)}, "error"
        except (TypeError, ValueError) as e:
            out, status = {"error": f"bad arguments for {name}: {e}"}, "error"
        images = out.get("images", []) if status == "ok" else []
        self.state["images_sent"] += len(images)
        self._save()
        if name != "tick":
            _jsonl(
                self.journal,
                {
                    "at": t0,
                    "seconds": round(time.time() - t0, 2),
                    "tool": name,
                    "args": args,
                    "status": status,
                    "images": len(images),
                    "text": (out.get("text") or out.get("error") or "")[:2000],
                },
            )
        if status == "error":
            return {"ok": False, "error": out["error"]}
        return {
            "ok": True,
            "text": out.get("text", ""),
            "finish": bool(out.get("finish")),
            "images": [base64.b64encode(b).decode() for b in images],
            **{k: v for k, v in out.items() if k in ("notice", "condense", "close")},
        }

    def condense_due(self) -> dict:
        n = self.gateway.requests
        if (
            self.gateway.context_tokens >= self.gateway.context_limit
            and n - self.state.get("last_condensed", -6) >= 6
        ):
            self.state["last_condensed"] = n
            return {"condense": True}
        return {}

    def budget_text(self) -> dict:
        return {
            "model_budget": self.gateway.summary(),
            "time": {
                "elapsed_min": round(self.elapsed() / 60, 1),
                "limit_min": self.time_limit_s / 60,
            },
            "steps_since_progress": self.state["since_progress"],
            "no_progress_limit": NO_PROGRESS_STEPS,
        }
