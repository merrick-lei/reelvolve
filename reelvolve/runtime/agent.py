"""Run a single program stage inside an isolated workspace."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import time
import uuid
from contextlib import suppress
from pathlib import Path
from subprocess import TimeoutExpired

import httpx
from openhands.sdk import LLM, Agent, Conversation, Tool
from openhands.sdk.context import AgentContext
from openhands.sdk.context.condenser import LLMSummarizingCondenser
from openhands.sdk.event import MessageEvent
from openhands.sdk.event.condenser import CondensationRequest
from openhands.sdk.llm import ImageContent, Message, TextContent
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
from local import connect
from terminal import PTYPool, install_terminal_fix, wrap_terminal_executor

CONFIG: dict = {}
FINAL_TEXT_LIMIT = 20000
_PTY_POOL = None


def extract_final_text(events) -> str | None:
    """Return the last assistant MessageEvent text (truncated to FINAL_TEXT_LIMIT chars), or None."""
    for ev in reversed(list(events or ())):
        msg = getattr(ev, "llm_message", None)
        if msg is None or getattr(msg, "role", None) != "assistant":
            continue
        parts = []
        for item in getattr(msg, "content", None) or ():
            txt = getattr(item, "text", None)
            if isinstance(txt, str) and txt.strip():
                parts.append(txt)
        if parts:
            joined = "\n".join(parts)
            if len(joined) > FINAL_TEXT_LIMIT:
                marker = f"\n[truncated; original length: {len(joined)}]"
                return joined[: FINAL_TEXT_LIMIT - len(marker)] + marker
            return joined
    return None


def rpc(name: str, args: dict | None = None) -> dict:
    r = httpx.post(
        CONFIG["controller"] + "/rpc/" + name,
        json=args or {},
        headers={"Authorization": "Bearer " + CONFIG["token"]},
        timeout=httpx.Timeout(None, connect=30),
        trust_env=False,
    )
    r.raise_for_status()
    return r.json()


class BaseObservation(Observation):
    pass


class Forward(ToolExecutor):
    def __init__(self, name: str):
        self.name = name

    def __call__(self, action, conversation=None):
        args = action.model_dump(exclude={"kind"}, exclude_none=True)
        try:
            res = rpc(self.name, args)
        except Exception as e:  # noqa: BLE001
            return BaseObservation.from_text(
                f"tool transport error: {type(e).__name__}: {e}", is_error=True
            )
        if not res.get("ok"):
            return BaseObservation.from_text(res.get("error", "error"), is_error=True)
        content = [TextContent(text=res.get("text") or "(no text)")]
        for b64 in res.get("images", []):
            content.append(ImageContent(image_urls=["data:image/jpeg;base64," + b64]))
        if res.get("finish") and conversation is not None:
            from openhands.sdk.conversation.state import ConversationExecutionStatus

            conversation.state.execution_status = ConversationExecutionStatus.FINISHED
        return BaseObservation(content=content)


Crop = dict | None
CROP_DOC = 'Optional zoom: {"x":0.2,"y":0.1,"w":0.5,"h":0.5} as fractions of the frame.'


class PreviewAction(Action):
    times: list[float] | None = Field(
        default=None, description="Required unless frames is given: 1–16 times in seconds."
    )
    frames: list[int] | None = Field(default=None, description="Frame indices instead of times.")
    crop: Crop = Field(default=None, description=CROP_DOC)


class RenderVideoAction(Action):
    reason: str = Field(default="", description="Why you render now (one line).")


class ViewFramesAction(Action):
    times: list[float] | None = Field(
        default=None, description="Required unless frames is given: 1–16 times in seconds."
    )
    frames: list[int] | None = Field(default=None, description="Frame indices instead of times.")
    crop: Crop = Field(default=None, description=CROP_DOC)


class BudgetAction(Action):
    pass


class DeliverAction(Action):
    pass


class ViewProxyAction(Action):
    times: list[float] | None = Field(
        default=None, description="Required unless frames is given: 1–16 times in seconds."
    )
    frames: list[int] | None = Field(default=None, description="Frame indices instead of times.")
    crop: Crop = Field(default=None, description=CROP_DOC)


class ReadSourceAction(Action):
    path: str | None = Field(
        default=None, description='File to read, e.g. "case/main.js". Omit to list files.'
    )
    offset: int = Field(default=0, description="Character offset for long files.")


class SubmitAction(Action):
    text: str = Field(description="The complete video instruction text (at most 7000 characters).")
    use_proxy: bool = Field(description="Attach the proxy video as [@Video1].")
    images: list[int] = Field(
        description="Reference image numbers to attach, in order; the k-th becomes [@Imagek]."
    )


DESCRIPTIONS = {
    "preview": "Render the current scene source at the times (or frames) you give, 1–16 per call, and look at them "
    "(one image; a labelled grid for more than two). Also reports page errors, console errors, blocked "
    "requests and the camera. The first preview of each new source also checks that seek() is deterministic.",
    "render_video": "Render the complete video from the current source. Save a complete draft, check the spec, "
    "and return a 12-frame contact sheet. The latest draft is delivered if the stage closes early.",
    "view_frames": "Look at the latest complete draft at the times (or frames) you give, 1–16 per call, optionally zoomed.",
    "budget": "Report the remaining model budget, time and limits.",
    "deliver": "Deliver the latest draft. The source must be unchanged since the last render_video; handoff.txt, if "
    "present, is passed on. The base re-renders to confirm reproducibility (slow). Ends the session on success.",
    "view_proxy": "Look at the proxy at the times (or frames) you give, 1–16 per call, optionally zoomed.",
    "read_source": "List or read the delivered scene source (read-only).",
    "submit": "Submit the video request. Checked locally first (length, attachments, references); an invalid request "
    "costs nothing and can be fixed and resubmitted. A valid one ends the session.",
}
ACTIONS = {
    "preview": PreviewAction,
    "render_video": RenderVideoAction,
    "view_frames": ViewFramesAction,
    "budget": BudgetAction,
    "deliver": DeliverAction,
    "view_proxy": ViewProxyAction,
    "read_source": ReadSourceAction,
    "submit": SubmitAction,
}


def _make_tool(name: str):
    action = ACTIONS[name]
    cls_name = "".join(p.capitalize() for p in name.split("_")) + "Tool"

    def create(cls, conv_state=None, **params):
        return [
            cls(
                action_type=action,
                observation_type=BaseObservation,
                executor=Forward(name),
                description=DESCRIPTIONS[name],
            )
        ]

    tool_cls = type(
        cls_name, (ToolDefinition,), {"create": classmethod(create), "__module__": __name__}
    )
    register_tool(tool_cls.name, tool_cls)
    return tool_cls


BASE_TOOLS = {}


def register_actions(improving: bool):
    if improving:
        from improver_actions import TOOLS

        ACTIONS.clear()
        for name, (action, description) in TOOLS.items():
            ACTIONS[name] = action
            DESCRIPTIONS[name] = description
    BASE_TOOLS.update({name: _make_tool(name) for name in ACTIONS})


class Base:
    """The public policy interface. Private attributes are not a Python security boundary."""

    __slots__ = ("_role", "_sessions", "_terminal_rebuilds", "f_dir", "task", "workspace")

    def __init__(self, config: dict):
        self.workspace = Path(config["workspace"])
        self.task = config["task"]
        self.f_dir = Path(config["f_dir"])
        self._role = config["role"]
        self._sessions: list[dict] = []
        self._terminal_rebuilds: list[dict] = []

    def read(self, name: str) -> str:
        path = (self.f_dir / name).resolve()
        if Path(name).is_absolute() or not path.is_relative_to(self.f_dir.resolve().parent):
            raise ValueError("base.read path must stay inside this F copy")
        return path.read_text(encoding="utf-8")

    def image(self, path: str | Path) -> ImageContent:
        path = Path(path)
        path = (self.workspace / path).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError("Image must be inside the workspace.")
        data = path.read_bytes()
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        else:
            raise ValueError("base.image requires a PNG or JPEG image")
        return ImageContent(
            image_urls=["data:" + mime + ";base64," + base64.b64encode(data).decode()]
        )

    def call(self, name: str, **args) -> dict:
        """Call a role tool without a model turn or a no-progress tick."""
        allowed = CONFIG["base_tools"] + (["fallback"] if self._role == "f_video" else [])
        if name not in allowed:
            return {"ok": False, "error": f"unknown tool {name} for this role"}
        return rpc(name, args)

    def run_agent(
        self, *, instruction: str, message: list, name: str = "main", tools: list[str] | None = None
    ) -> dict:
        """Named sessions share the stage budget and workspace."""
        if not name or name in (".", "..") or Path(name).name != name:
            raise ValueError("Expected a single session name.")
        return run_session(self, instruction=instruction, message=message, name=name, tools=tools)


def _llm(usage_id: str) -> LLM:
    responses = CONFIG["protocol"] == "responses"
    return LLM(
        model="openai/" + CONFIG["model"].removeprefix("openai/"),
        base_url=CONFIG["controller"] + "/v1",
        api_key=CONFIG["token"],
        api_mode="responses" if responses else "chat",
        enable_encrypted_reasoning=False,
        native_tool_calling=True,
        stream=False,
        num_retries=0,
        timeout=CONFIG["timeout_seconds"] + 30,
        max_output_tokens=CONFIG["max_output_tokens"],
        max_input_tokens=CONFIG["context_limit"] + CONFIG["max_output_tokens"],
        caching_prompt=False,
        drop_params=True,
        usage_id=usage_id,
        capability_overrides={
            "supports_vision": True,
            "supports_responses_api": responses,
            "supports_sampling_params": False,
        },
    )


TOOL_USE_TEXT = """# Using tools (fixed by the base)

- Every model call re-reads the whole conversation, so the number of calls drives time and cost. When several
  tool calls do not depend on each other's results (e.g. reading two files, or an edit followed by a preview
  of the edited scene is NOT independent), issue them together in one response.
- Prefer one larger edit (or rewriting a file with `create`) over many small `str_replace` edits.
- Think in your own reasoning; there is no separate tool for thinking.
- One response holds at most {max_tokens} output tokens, your reasoning included. A tool call cut off at that limit arrives incomplete and is rejected (for example, `file_editor` then reports a missing `file_text`).
"""


def _native_tools(workspace: Path) -> list[Tool]:
    install_terminal_fix()
    from openhands.tools.file_editor import FileEditorTool
    from openhands.tools.glob import GlobTool
    from openhands.tools.grep import GrepTool
    from openhands.tools.terminal import TerminalTool

    env = {
        "PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin",
        "HOME": str(workspace),
        "TMPDIR": str(workspace / ".tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "en_US.UTF-8",
    }
    return [
        Tool(name=FileEditorTool.name),
        Tool(name=GlobTool.name),
        Tool(name=GrepTool.name),
        Tool(
            name=TerminalTool.name,
            params={"terminal_type": "subprocess", "shell_path": "/bin/bash", "env": env},
        ),
    ]


def session_tools(workspace: Path, names: list[str] | None) -> list[Tool]:
    native = _native_tools(workspace) if CONFIG["native_tools"] else []
    available = {tool.name: tool for tool in native}
    available.update({name: Tool(name=BASE_TOOLS[name].name) for name in CONFIG["base_tools"]})
    if names is None:
        return list(available.values())
    if not isinstance(names, list) or any(
        not isinstance(n, str) or n not in available for n in names
    ):
        raise ValueError("tools must be a subset of this role: " + ", ".join(available))
    return [available[n] for n in dict.fromkeys(names)]


def _close(conversation) -> None:
    with suppress(KeyError, AttributeError, OSError, TimeoutExpired, RuntimeError):
        from openhands.tools.terminal import TerminalTool

        term = conversation.agent.tools_map[TerminalTool.name].executor._session.terminal
        if term.process and term.process.poll() is None:
            term._write_pty(b"exit\n")
            term.process.wait(timeout=2)
        if term.reader_thread:
            term.reader_thread.join(timeout=1)
    conversation.close()


def _last_event_is_no_tool_assistant(events) -> bool:
    for ev in reversed(list(events or ())):
        if type(ev).__name__ == "ActionEvent":
            return False
        msg = getattr(ev, "llm_message", None)
        if msg is not None and getattr(msg, "role", None) == "assistant":
            return not bool(getattr(msg, "tool_calls", None))
    return False


def _should_resume_after_truncation(
    conv,
    closed: dict,
    seen_keys: set[str],
    *,
    enabled: bool = False,
    max_resumes: int = 3,
) -> tuple[bool, str | None, str | None]:
    """Intercept false-finish or thinking-only STUCK when the last reply hit max_tokens without a tool call."""
    if not enabled or closed.get("reason") is not None or len(seen_keys) >= max_resumes:
        return False, None, None
    from openhands.sdk.conversation.state import ConversationExecutionStatus

    if conv.state.execution_status not in (
        ConversationExecutionStatus.FINISHED,
        ConversationExecutionStatus.STUCK,
    ):
        return False, None, None
    branch = (
        conv.state.active_branch() if hasattr(conv.state, "active_branch") else conv.state.events
    )
    if not _last_event_is_no_tool_assistant(branch):
        return False, None, None
    try:
        st = rpc("_truncation_status")
    except Exception:  # noqa: BLE001
        return False, None, None
    if not st.get("ok") or not st.get("last_truncated"):
        return False, None, None
    key = st.get("last_call_key") or f"trunc-{len(seen_keys) + 1}"
    if key in seen_keys:
        return False, None, None
    return True, key, str(st.get("last_truncation_reason") or "max_tokens")


def run_session(base: Base, *, instruction: str, message: list, name: str, tools=None) -> dict:
    state = rpc("_stage_status")
    if not state.get("ok"):
        raise RuntimeError("cannot query controller stage state: " + str(state.get("error")))
    if state["ended"]:
        out = {
            "name": name,
            "status": "stage_ended",
            "closed_by_base": state["reason"],
            "reason": state["reason"],
            "final_text": None,
        }
        base._sessions.append(out)
        return out
    ws = base.workspace
    selected_tools = session_tools(ws, tools)
    (ws / ".tmp").mkdir(exist_ok=True)
    llm = _llm(f"{base._role}-{name}")

    condenser = LLMSummarizingCondenser(
        llm=_llm(f"{base._role}-{name}-condenser"),
        max_size=CONFIG["condense_events"],
        max_tokens=None,
        keep_first=2,
        hard_context_reset_max_retries=1,
    )
    agent = Agent(
        llm=llm,
        tools=selected_tools,
        condenser=condenser,
        include_default_tools=["FinishTool"],
        agent_context=AgentContext(
            system_message_suffix=f"Workspace: {ws}. Use absolute paths for file_editor.\n"
            + CONFIG["spec"]
            + "\n\n"
            + TOOL_USE_TEXT.format(max_tokens=CONFIG["max_output_tokens"])
            + "\n\n"
            + instruction,
            load_user_skills=False,
            load_public_skills=False,
        ),
    )
    holder: dict = {}
    closed: dict = {}

    trunc_enabled = True

    def on_event(event):
        conv = holder.get("c")
        if conv is None:
            return
        ename = type(event).__name__
        if ename == "MessageEvent":
            if trunc_enabled and getattr(event, "source", None) == "agent":
                try:
                    t_res = rpc("_truncation_notice")
                except Exception:  # noqa: BLE001
                    return
                if t_res.get("ok") and t_res.get("notice"):
                    conv._on_event(
                        MessageEvent(
                            source="environment",
                            llm_message=Message(
                                role="user",
                                content=[TextContent(text="Base notice: " + t_res["notice"])],
                            ),
                        )
                    )
            return
        if ename != "ObservationEvent":
            return
        try:
            res = rpc("tick", {"tool": getattr(event, "tool_name", "")})
        except Exception:  # noqa: BLE001
            return
        if res.get("notice"):
            conv._on_event(
                MessageEvent(
                    source="environment",
                    llm_message=Message(
                        role="user", content=[TextContent(text="Base notice: " + res["notice"])]
                    ),
                )
            )
        if res.get("condense"):
            conv._on_event(CondensationRequest())
        if res.get("close"):
            from openhands.sdk.conversation.state import ConversationExecutionStatus

            closed["reason"] = res["close"]
            conv.state.execution_status = ConversationExecutionStatus.FINISHED

    sess_dir = ws / ".session" / name
    conv_id_file = sess_dir / "conversation_id"
    resume = conv_id_file.exists()
    sess_dir.mkdir(parents=True, exist_ok=True)
    if not resume:
        conv_id_file.write_text(str(uuid.uuid4()))
    conv = Conversation(
        agent=agent,
        workspace=str(ws),
        persistence_dir=str(sess_dir / "history"),
        conversation_id=uuid.UUID(conv_id_file.read_text().strip()),
        max_iteration_per_run=CONFIG["max_iterations"],
        visualizer=None,
        delete_on_close=False,
        callbacks=[on_event],
    )
    holder["c"] = conv

    if hasattr(conv, "_ensure_agent_ready"):
        conv._ensure_agent_ready()
    if int(CONFIG.get("pty_max_rebuilds") or 0) > 0:
        from openhands.tools.terminal import TerminalTool

        term_tool = conv.agent.tools_map.get(TerminalTool.name)
        if term_tool is not None and getattr(term_tool, "executor", None) is not None:
            wrap_terminal_executor(
                term_tool.executor,
                max_rebuilds=int(CONFIG["pty_max_rebuilds"]),
                pty_pool=_PTY_POOL,
                on_rebuild=lambda ev: base._terminal_rebuilds.append(ev),
            )
    if not resume:
        content = [TextContent(text=m) if isinstance(m, str) else m for m in message]
        conv.send_message(Message(role="user", content=content))
    t0 = time.time()
    error = None
    final_text = None
    truncation_resumes: list[dict] = []
    seen_trunc_keys: set[str] = set()
    try:
        while True:
            conv.run()
            should_resume, tkey, treason = _should_resume_after_truncation(
                conv,
                closed,
                seen_trunc_keys,
                enabled=trunc_enabled,
            )
            if not should_resume or tkey is None:
                break
            seen_trunc_keys.add(tkey)
            truncation_resumes.append({"call_key": tkey[:24], "reason": treason, "at": time.time()})
            from openhands.sdk.conversation.state import ConversationExecutionStatus

            conv.state.execution_status = ConversationExecutionStatus.IDLE
            conv.send_message(
                Message(
                    role="user",
                    content=[
                        TextContent(
                            text=(
                                f"Base notice: Your previous response was truncated at the output token limit ({treason}) "
                                "before issuing a tool call. The session has NOT finished. Keep reasoning concise, inspect "
                                "any partial file changes, and call a tool directly in smaller steps."
                            )
                        )
                    ],
                )
            )
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {str(e)[:1500]}"
    finally:
        status = str(conv.state.execution_status.value)
        active_ev = (
            list(conv.state.active_branch())
            if hasattr(conv.state, "active_branch")
            else list(conv.state.events)
        )
        final_text = extract_final_text(active_ev)
        errors = [
            str(getattr(e, "detail", "") or getattr(e, "error", ""))[:500]
            for e in active_ev
            if type(e).__name__ in ("ConversationErrorEvent", "AgentErrorEvent")
        ][-5:]
        _close(conv)
    out = {
        "name": name,
        "status": status,
        "closed_by_base": closed.get("reason"),
        "error": error,
        "error_events": errors,
        "seconds": round(time.time() - t0, 1),
        "resumed": resume,
        "final_text": final_text,
        "truncation_resumes": truncation_resumes,
    }

    base._sessions.append(out)
    return out


def main():
    global CONFIG, _PTY_POOL
    CONFIG = json.loads(sys.stdin.readline())
    CONFIG["controller"] = connect(CONFIG["controller"])
    if CONFIG.get("pty_pool"):
        import pty

        _PTY_POOL = PTYPool(CONFIG["pty_pool"])
        pty.openpty = _PTY_POOL.openpty
    register_actions(CONFIG["role"] == "m")
    base = Base(CONFIG)
    sys.path.insert(0, str(base.f_dir))
    spec = importlib.util.spec_from_file_location("policy", base.f_dir / "policy.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    entry = getattr(policy, CONFIG["entry"])
    entry(base.task, base)
    result = {
        "sessions": [
            {k: row.get(k) for k in ("name", "status", "closed_by_base", "seconds", "error")}
            for row in base._sessions
        ]
    }
    print(json.dumps({"result": result}, default=str), flush=True)


if __name__ == "__main__":
    main()
