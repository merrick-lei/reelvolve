"""Optional UTF-8 handoff.txt; length means len() of the decoded Python string."""

from pathlib import Path

MAX_CHARS = 30_000


class HandoffError(ValueError):
    pass


def read_text(work: Path, *, closing: bool = False) -> str | None:
    """Delivery validates; closing ignores invalid encoding and truncates long text, including its notice."""
    path = Path(work) / "handoff.txt"
    if not path.exists():
        return None
    if not path.resolve().is_relative_to(Path(work).resolve()):
        if closing:
            return None
        raise HandoffError("handoff.txt must be inside the workspace")
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        if closing:
            return None
        raise HandoffError("handoff.txt must be readable UTF-8 text") from e
    if len(text) > MAX_CHARS:
        if not closing:
            raise HandoffError(
                f"handoff.txt has {len(text)} decoded Python characters; limit is {MAX_CHARS}"
            )
        notice = f"\n[truncated; original length: {len(text)} characters]"
        text = text[: MAX_CHARS - len(notice)] + notice
    return text
