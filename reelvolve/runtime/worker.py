"""Start a credential-free program worker and collect its session summaries."""

from __future__ import annotations

import json
import os
import pty
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from reelvolve.models.llm.client import ModelError

from .controller import controller
from .sandbox import isolated_command
from .workspace import PLAN_READ_ONLY, SCENE_READ_ONLY


def run_stage(session, program: Path, work: Path, payload: dict, instructions: str):
    is_scene = session.scope == "f_code"
    improving = session.scope == "m"
    native = is_scene or improving
    client = session.gateway
    runtime = work.parent / "runtime"
    runtime.mkdir()
    for name in ["agent.py", "terminal.py", "local.py"]:
        shutil.copyfile(Path(__file__).with_name(name), runtime / name)
    if improving:
        actions = Path(__file__).resolve().parents[1] / "evolution" / "actions.py"
        shutil.copyfile(actions, runtime / "improver_actions.py")
    temp = work / ".tmp"
    temp.mkdir(exist_ok=True)
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "HOME": str(work),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(temp),
        "OH_PERSISTENCE_DIR": str(work / ".openhands"),
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "TIKTOKEN_CACHE_DIR": str(temp),
        "NO_COLOR": "1",
        "OPENHANDS_SUPPRESS_BANNER": "1",
    }
    with controller(session, runtime) as (address, token):
        command = isolated_command(
            work,
            runtime,
            program,
            session.readonly if improving else (SCENE_READ_ONLY if is_scene else PLAN_READ_ONLY),
            address,
        )
        pairs = []
        if native and sys.platform == "darwin":
            try:
                for _ in range(6):
                    pairs.append(pty.openpty())
            except OSError:
                for pair in pairs:
                    for fd in pair:
                        os.close(fd)
                raise
        descriptors = tuple(fd for pair in pairs for fd in pair)
        config = {
            "role": session.scope,
            "entry": "run_m" if improving else ("build_proxy" if is_scene else "plan_video"),
            "f_dir": str(program / session.scope),
            "task": payload,
            "spec": instructions,
            "workspace": str(work),
            "controller": address,
            "token": token,
            "base_tools": list(session.tools),
            "native_tools": native,
            "model": client.config.model,
            "protocol": client.config.protocol,
            "timeout_seconds": client.config.timeout_seconds,
            "max_output_tokens": client.config.max_output_tokens,
            "context_limit": client.context_limit,
            "max_iterations": client.limits.max_requests + 20,
            "condense_events": 400,
            "pty_pool": pairs,
            "pty_max_rebuilds": 3,
        }
        try:
            result = _launch(
                command,
                work,
                env,
                descriptors,
                config,
                session.time_limit_s + session.extra_timeout
                if improving
                else session.time_limit_s + 300,
            )
        finally:
            for fd in descriptors:
                os.close(fd)
    if client.error:
        raise ModelError(client.error)
    failed = [r for r in result["sessions"] if r.get("error") or r["status"].lower() == "error"]
    if failed and not client.exhausted:
        raise RuntimeError(
            f"Agent session {failed[0]['name']} failed. Check the endpoint's multimodal tool support."
        )
    return {
        "sessions": [{k: v for k, v in s.items() if k != "error"} for s in result["sessions"]],
        "usage": client.summary(),
    }


def _launch(command, work, env, descriptors, config, timeout):
    with subprocess.Popen(
        command,
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=descriptors,
        start_new_session=True,
    ) as process:
        try:
            output, stderr = process.communicate(
                input=(json.dumps(config) + "\n").encode(), timeout=timeout
            )
        except BaseException:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
    if process.returncode == 0:
        for line in reversed(output.splitlines()):
            if line.startswith(b'{"result"'):
                return json.loads(line)["result"]
    detail = stderr.decode(errors="replace").strip().splitlines()
    message = (
        detail[-1][:300].replace(config["token"], "[redacted]") if detail else "No worker output"
    )
    raise RuntimeError(f"{config['role']} worker exited with {process.returncode}. {message}")
