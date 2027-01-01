"""Check changes, detect task-specific edits and require evidence for small gains."""

from __future__ import annotations

import py_compile
import re
import tempfile
from pathlib import Path

PROMPT_FRAGMENT = 20
TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".js",
    ".json",
    ".txt",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".css",
    ".mjs",
}
WITHIN_NOISE_PREFIX = "submitting within noise because:"
STANDARD_F_FILES = frozenset(
    {
        "f_code/policy.py",
        "f_code/instruction.md",
        "f_code/__init__.py",
        "f_video/policy.py",
        "f_video/instruction.md",
        "f_video/__init__.py",
        "README.md",
    }
)


def validate_tree(root: Path) -> None:
    """Never let controller reads escape the F copy via candidate-created symlinks."""
    root = Path(root)
    if root.is_symlink():
        raise ValueError("F root must not be a symbolic link")
    resolved = root.resolve()
    for path in root.rglob("*"):
        if path.is_symlink() and (path.is_dir() or not path.resolve().is_relative_to(resolved)):
            raise ValueError("F contains an escaping or directory symbolic link")


def _files(root: Path) -> dict[str, bytes]:
    validate_tree(root)
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(Path(root).rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith(".pyc")
    }


def changed_files(parent: Path, candidate: Path) -> dict[str, str]:
    a, b = _files(parent), _files(candidate)
    return {
        rel: "added" if rel not in a else "removed" if rel not in b else "modified"
        for rel in sorted(set(a) | set(b))
        if a.get(rel) != b.get(rel)
    }


def added_text(parent: Path, candidate: Path, changes: dict[str, str]) -> str:
    lines = []
    for rel, kind in changes.items():
        if kind == "removed" or Path(rel).suffix not in TEXT_SUFFIXES:
            continue
        new = (Path(candidate) / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        old = (
            set((Path(parent) / rel).read_text(encoding="utf-8", errors="replace").splitlines())
            if kind == "modified"
            else set()
        )
        lines.extend(line for line in new if line not in old)
    return "\n".join(lines)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def special_cases(text: str, dev_prompts: dict[str, str], n: int = PROMPT_FRAGMENT) -> list[str]:
    found = [f"task id {task}" for task in sorted(dev_prompts) if task in text]
    body = _norm(text)
    for task, prompt in sorted(dev_prompts.items()):
        p = _norm(prompt)
        pieces = {p[i : i + n] for i in range(max(len(p) - n + 1, 0))}
        hit = next(
            (
                body[i : i + n]
                for i in range(max(len(body) - n + 1, 0))
                if body[i : i + n] in pieces
            ),
            None,
        )
        if hit:
            found.append(f'a {n}-character piece of a development prompt: "{hit}"')
    return found


def standalone_problems(candidate: Path) -> list[str]:
    """Compile every Python file without executing it or writing into the candidate."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="gate-compile-") as tmp:
        for path in sorted(Path(candidate).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                py_compile.compile(str(path), cfile=str(Path(tmp) / "check.pyc"), doraise=True)
            except py_compile.PyCompileError as error:
                problems.append(
                    f"{path.relative_to(candidate)} does not compile: {str(error)[-300:]}"
                )
    return problems


def _composite_d_within_noise_or_negative(comp_d: dict | None) -> bool:
    """Return True if a compare overall composite delta_D is negative/zero or within ±2 SE of zero."""
    if not isinstance(comp_d, dict):
        return False
    mean_delta = comp_d.get("mean_delta")
    se = comp_d.get("se")
    if not isinstance(mean_delta, (int, float)) or isinstance(mean_delta, bool):
        return False
    md = float(mean_delta)
    if md <= 0.0:
        return True
    if isinstance(se, (int, float)) and not isinstance(se, bool) and se > 0:
        return abs(md) <= 2.0 * float(se) + 1e-12
    return abs(md) <= 1e-12


def _has_within_noise_explanation(submission_text: str) -> bool:
    for line in (submission_text or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith(WITHIN_NOISE_PREFIX):
            rest = stripped[len(WITHIN_NOISE_PREFIX) :].strip()
            if rest:
                return True
    return False


def assert_sources(root):
    """Require a bounded, self-contained tree of text sources."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected a program directory.")
    size = 0
    for item in root.rglob("*"):
        if item.is_symlink() or not (item.is_file() or item.is_dir()):
            raise ValueError("Only regular files and folders are allowed.")
        if item.is_file() and "__pycache__" not in item.parts:
            size += item.stat().st_size
            if (
                item.suffix.lower()
                not in TEXT_SUFFIXES
                | {".glsl", ".wgsl", ".ts", ".jsx", ".frag", ".vert", ".csv", ".sh", ".rst", ".mdx"}
                or size > 8_000_000
            ):
                raise ValueError("Programs may contain up to 8 MB of source files.")
            item.read_text(encoding="utf-8")


def assert_program(root):
    from ..runtime.workspace import program_hash

    assert_sources(root)
    return program_hash(root)


def test_program(root):
    """Compile source, then execute each candidate test with no network or credentials."""
    import shutil
    import subprocess

    from ..runtime.sandbox import isolated_command

    assert_program(root)
    errors = standalone_problems(root)
    node = shutil.which("node")
    if node:
        for path in sorted([*root.rglob("*.js"), *root.rglob("*.mjs")]):
            result = subprocess.run(
                [node, "--check", "--input-type=module"],
                input=path.read_bytes(),
                check=False,
                capture_output=True,
                timeout=20,
                env={},
            )
            if result.returncode:
                errors.append(f"Invalid JavaScript in {path.relative_to(root)}")
    tests = sorted(root.glob("f_*/tests/*.py"))
    for script in tests:
        with tempfile.TemporaryDirectory(prefix="program-test-") as temp:
            runtime = Path(temp).resolve()
            work = runtime / "work"
            work.mkdir()
            (runtime / "agent.py").write_text(
                "import os,sys,runpy\nfrom pathlib import Path\n"
                "p=Path(sys.argv[1]);os.chdir(p.parent.parent);sys.path.insert(0,str(p.parent.parent))\n"
                "runpy.run_path(str(p),run_name='__main__')\n"
            )
            scratch = work / "program"
            shutil.copytree(root, scratch, copy_function=shutil.copyfile)
            for folder in [scratch, *(p for p in scratch.rglob("*") if p.is_dir())]:
                folder.chmod(0o700)
            command = isolated_command(work, runtime, scratch, (), None)
            try:
                result = subprocess.run(
                    [*command, str(scratch / script.relative_to(root))],
                    cwd=work,
                    capture_output=True,
                    timeout=120,
                    check=False,
                    env={"HOME": str(work), "TMPDIR": str(work), "PATH": "/usr/bin:/bin"},
                )
                if result.returncode:
                    text = (
                        (result.stdout + result.stderr)
                        .decode(errors="replace")
                        .replace(str(root), "f")
                    )
                    errors.append(f"{script.relative_to(root)} failed. {text[-800:]}")
            except subprocess.TimeoutExpired:
                errors.append(f"{script.relative_to(root)} timed out.")
    return {
        "passed": not errors,
        "errors": errors,
        "tests": len(tests),
        "javascript_checked": bool(node),
    }
