"""Manage terminal descriptors inherited by isolated workers."""

import fcntl
import os
import termios
import time
from contextlib import suppress

PTY_ERROR_MARKERS = (
    "errno 5",
    "failed to write to pty",
    "unified session is not initialized",
    "input/output error",
)


class PTYPool:
    """Pool of pre-opened (master, slave) PTY pairs inherited across sandbox-exec.

    Dispenses a fresh pair on each `openpty()` call so OpenHands internal resets
    (`_reset_single_session`) and explicit rebuilds never reuse a dead/closed PTY.
    """

    def __init__(self, pairs: list[list[int]]):
        self._pairs = [(int(m), int(s)) for m, s in pairs]
        self._next = 0
        self._dispensed: list[tuple[int, int]] = []

    def openpty(self) -> tuple[int, int]:
        if not self._pairs:
            raise OSError("no PTY pairs available in pool")
        if self._next < len(self._pairs):
            m, s = self._pairs[self._next]
            self._next += 1
            self._dispensed.append((m, s))
            return os.dup(m), os.dup(s)
        raise OSError("PTY pool exhausted")

    def remaining(self) -> int:
        return max(0, len(self._pairs) - self._next)

    def advance(self) -> bool:
        """Close the oldest dispensed pair if any and report whether unused pairs remain."""
        if self._dispensed:
            old_m, old_s = self._dispensed.pop(0)
            for fd in (old_m, old_s):
                try:
                    os.close(fd)
                except OSError:
                    pass
        return self._next < len(self._pairs)


def _is_pty_error_text(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in PTY_ERROR_MARKERS)


def _observation_text(obs) -> str:
    content = getattr(obs, "content", None) or ()
    parts = [getattr(c, "text", "") for c in content if getattr(c, "text", None)]
    return "\n".join(parts) if parts else str(obs)


def wrap_terminal_executor(
    executor,
    *,
    max_rebuilds: int = 3,
    pty_pool: PTYPool | None = None,
    on_rebuild=None,
    session_factory=None,
    observation_factory=None,
):
    """Bound retries when a terminal loses its controlling descriptor."""
    if getattr(executor, "_reelvolve_pty_wrapped", False):
        return executor

    orig_exec = executor._execute_single_session
    state = {"rebuilds": 0, "disabled": False}

    def _make_obs(text: str, command: str):
        if observation_factory is not None:
            return observation_factory(text=text, is_error=True, command=command, exit_code=-1)
        from openhands.tools.terminal.definition import TerminalObservation

        return TerminalObservation.from_text(
            text=text, is_error=True, command=command, exit_code=-1
        )

    def _disabled_obs(cmd: str, detail: str = ""):
        suffix = f" ({detail[:160]})" if detail else ""
        return _make_obs(
            f"Terminal is disabled after {max_rebuilds} PTY rebuild failures{suffix}; "
            f"use file_editor to continue.",
            cmd,
        )

    def _rebuild(err_detail: str) -> tuple[bool, str]:
        if state["rebuilds"] >= max_rebuilds:
            state["disabled"] = True
            return False, err_detail
        state["rebuilds"] += 1
        ev = {
            "attempt": state["rebuilds"],
            "error": err_detail[:300],
            "at": time.time(),
            "ok": False,
        }
        with suppress(OSError, RuntimeError):
            if getattr(executor, "_session", None) is not None:
                executor._session.close()
        if pty_pool is not None:
            pty_pool.advance()
        factory = session_factory
        if factory is None:
            from openhands.tools.terminal.impl import create_terminal_session

            factory = create_terminal_session
        try:
            new_session = factory(
                work_dir=getattr(executor, "_working_dir", os.getcwd()),
                username=getattr(executor, "_username", None),
                no_change_timeout_seconds=getattr(executor, "_no_change_timeout_seconds", None),
                terminal_type=getattr(executor, "_terminal_type", None) or "subprocess",
                shell_path=getattr(executor, "shell_path", "/bin/bash"),
                env=getattr(executor, "_env", None),
            )
            new_session.initialize()
            executor._session = new_session
            ev["ok"] = True
        except Exception as exc:  # noqa: BLE001
            rebuild_err = f"{type(exc).__name__}: {exc}"
            ev["rebuild_error"] = rebuild_err[:300]
            if on_rebuild is not None:
                on_rebuild(ev)
            if state["rebuilds"] >= max_rebuilds:
                state["disabled"] = True
            return False, rebuild_err
        if on_rebuild is not None:
            on_rebuild(ev)
        return True, ""

    def _wrapped(action, conversation=None):
        cmd = getattr(action, "command", "")
        if state["disabled"]:
            return _disabled_obs(cmd)

        last_err = ""
        while True:
            try:
                obs = orig_exec(action, conversation)
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                if not (isinstance(exc, OSError) or _is_pty_error_text(msg)):
                    raise
                last_err = msg
                ok, rb_err = _rebuild(msg)
                if state["disabled"]:
                    return _disabled_obs(cmd, rb_err or last_err)
                if not ok:
                    last_err = rb_err or last_err
                    if state["rebuilds"] >= max_rebuilds:
                        state["disabled"] = True
                        return _disabled_obs(cmd, last_err)
                    continue
                continue

            obs_text = _observation_text(obs)
            if getattr(obs, "is_error", False) and _is_pty_error_text(obs_text):
                last_err = obs_text
                ok, rb_err = _rebuild(obs_text)
                if state["disabled"]:
                    return _disabled_obs(cmd, rb_err or last_err)
                if not ok:
                    last_err = rb_err or last_err
                    if state["rebuilds"] >= max_rebuilds:
                        state["disabled"] = True
                        return _disabled_obs(cmd, last_err)
                    continue
                continue
            return obs

    executor._execute_single_session = _wrapped
    executor._reelvolve_pty_wrapped = True
    executor._reelvolve_pty_state = state
    return executor


def _controlling_terminal_setsid() -> None:
    """Runs in the forked child just before bash starts: a new session whose controlling terminal is the PTY slave
    that is already on fd 0."""
    os.setsid()
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


def install_terminal_fix() -> None:
    """Give bash a controlling terminal for heredoc completion markers."""
    from openhands.tools.terminal.terminal import subprocess_terminal as module

    real = module.subprocess
    if getattr(real, "reelvolve_controlling_terminal", False):
        return

    class _Subprocess:
        reelvolve_controlling_terminal = True

        def __getattr__(self, name):
            return getattr(real, name)

        @staticmethod
        def Popen(*args, **kwargs):
            if kwargs.get("preexec_fn") is os.setsid:
                kwargs["preexec_fn"] = _controlling_terminal_setsid
            return real.Popen(*args, **kwargs)

    module.subprocess = _Subprocess()
