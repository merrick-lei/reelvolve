"""Fail closed when the system cannot isolate a program."""

import json
import shutil
import sys
from pathlib import Path


def check_sandbox():
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        return
    if sys.platform == "linux" and shutil.which("bwrap"):
        return
    raise RuntimeError(
        "Isolated workers require sandbox-exec on macOS or Bubblewrap (bwrap) on Linux."
    )


def sandbox_profile(
    workspace: Path, *, read_roots=(), readonly_in_workspace=(), port: int | None
) -> str:
    """Restrict writes to the workspace and network access to this stage's controller."""

    def q(x):
        return json.dumps(str(Path(x).resolve()))

    roots = [
        workspace,
        Path(sys.base_prefix),
        Path(sys.prefix),
        Path("/usr/lib"),
        Path("/usr/share"),
        Path("/private/var/db/dyld"),
        Path("/bin"),
        Path("/usr/bin"),
        Path("/private/etc"),
        *map(Path, read_roots),
    ]
    system = '(require-all (subpath "/System") (require-not (subpath "/System/Volumes/Data")))'
    rules = [
        "(version 1)",
        "(deny default)",
        "(allow sysctl-read)",
        "(allow file-read-metadata)",
        f"(allow file-read* {system})",
        f"(allow file-map-executable {system})",
        "(allow file-read* " + " ".join(f"(subpath {q(x)})" for x in roots) + ")",
        "(allow file-map-executable " + " ".join(f"(subpath {q(x)})" for x in roots) + ")",
        (
            '(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom") '
            '(literal "/dev/tty") (literal "/dev/dtracehelper"))'
        ),
        '(allow mach-lookup (global-name "com.apple.system.logger"))',
        f'(allow file-write* (subpath {q(workspace)}) (literal "/dev/null") (literal "/dev/tty"))',
        '(allow file-ioctl (literal "/dev/tty") (regex #"^/dev/ttys[0-9]+$"))',
        '(allow file-read* file-map-executable (literal "/usr/sbin/taskpolicy"))',
        (
            f'(allow process-exec (literal {q(sys.executable)}) (subpath "/bin") (subpath "/usr/bin") '
            '(literal "/usr/sbin/taskpolicy") '
            f"(subpath {q(sys.prefix)}) (subpath {q(sys.base_prefix)}))"
        ),
        "(allow process-fork)",
        "(allow signal (target same-sandbox))",
    ]
    if port is not None:
        rules.append(f'(allow network-outbound (remote tcp "localhost:{int(port)}"))')
    for rel in readonly_in_workspace:
        rules.append(f"(deny file-write* (subpath {q(workspace / rel)}))")
    return "\n".join(rules) + "\n"


def isolated_command(workspace, runtime, program, readonly, address):
    check_sandbox()
    python = [sys.executable, "-I", "-B", str(runtime / "agent.py")]
    if sys.platform == "darwin":
        profile = sandbox_profile(
            workspace,
            read_roots=(runtime, program),
            readonly_in_workspace=readonly,
            port=int(address.rsplit(":", 1)[1]) if address else None,
        )
        return ["/usr/bin/sandbox-exec", "-p", profile, *python]

    cmd = [
        shutil.which("bwrap"),
        "--die-with-parent",
        "--unshare-all",
        "--new-session",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]
    roots = [
        "/usr",
        "/bin",
        "/sbin",
        "/lib",
        "/lib64",
        "/etc/ld.so.cache",
        "/etc/fonts",
        "/etc/passwd",
        "/etc/group",
        "/etc/alternatives",
        "/etc/localtime",
        sys.base_prefix,
        sys.prefix,
        str(runtime),
        str(program),
    ]
    for root in dict.fromkeys(roots):
        if Path(root).exists() and root != "/":
            cmd.extend(["--ro-bind", root, root])
    cmd.extend(["--bind", str(workspace), str(workspace)])
    for name in readonly:
        if (workspace / name).exists():
            path = str(workspace / name)
            cmd.extend(["--ro-bind", path, path])
    return [*cmd, "--chdir", str(workspace), "--", *python]
