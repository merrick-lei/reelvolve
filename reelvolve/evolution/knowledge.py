"""Validate cross-round hypotheses, evidence and handover notes."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import checks as G

HYPOTHESIS_STATUSES = frozenset({"open", "confirmed", "ruled_out", "parked"})
HYPOTHESIS_REQUIRED_KEYS = frozenset(
    {
        "id",
        "opened_round",
        "status",
        "statement",
        "evidence",
        "next_test",
        "last_updated_round",
    }
)
HYPOTHESIS_OPTIONAL_KEYS = frozenset({"closed_reason"})
HYPOTHESIS_ALLOWED_KEYS = HYPOTHESIS_REQUIRED_KEYS | HYPOTHESIS_OPTIONAL_KEYS
EVIDENCE_ITEM_KEYS = frozenset({"round", "labels", "n"})


def _extract_handover_section(text: str, heading: str) -> str:
    if not text:
        return ""
    pattern = re.compile(rf"^##\s+{re.escape(heading)}\s*$", re.IGNORECASE | re.MULTILINE)
    m = pattern.search(text)
    if not m:
        return ""
    rest = text[m.end() :]
    nxt = re.search(r"^##\s+", rest, re.MULTILINE)
    section = rest[: nxt.start()] if nxt else rest
    return section.strip()


def load_hypotheses(path: Path) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise TypeError("hypotheses.json must be a JSON array")
    return data


def _is_none_only(text: str) -> bool:
    cleaned = re.sub(r"[\s.\-_*`]+", "", (text or "").strip()).lower()
    return cleaned in ("", "none", "na", "n/a")


def validate_hypotheses(
    current,
    previous: list[dict],
    *,
    round_no: int,
    dev_prompts: dict[str, str] | None = None,
    forbidden_ids=(),
    handover_text: str | None = None,
) -> list[str]:
    """Validate M's hypotheses.json schema, state transitions, non-deletion, no-leakage, and handover sync.

    Base NEVER evaluates the scientific validity of `statement` — only format, transitions, and hygiene.
    """
    errors: list[str] = []
    if not isinstance(current, list):
        return ["hypotheses.json must be a JSON list of hypothesis objects"]

    prev_by_id: dict[str, dict] = {}
    for row in previous or ():
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            prev_by_id[row["id"]] = row

    curr_by_id: dict[str, dict] = {}
    for idx, row in enumerate(current):
        tag = f"entry[{idx}]"
        if not isinstance(row, dict):
            errors.append(f"{tag}: must be a JSON object")
            continue
        missing = sorted(HYPOTHESIS_REQUIRED_KEYS - set(row))
        extra = sorted(set(row) - HYPOTHESIS_ALLOWED_KEYS)
        if missing:
            errors.append(f"{tag}: missing required key(s): {missing}")
        if extra:
            errors.append(f"{tag}: unknown key(s): {extra}")
        hid = row.get("id")
        if not isinstance(hid, str) or not hid.strip():
            errors.append(f"{tag}: id must be a nonempty string")
            continue
        tag = f"hypothesis {hid}"
        if hid in curr_by_id:
            errors.append(f"{tag}: duplicate id")
            continue
        curr_by_id[hid] = row

        status = row.get("status")
        if status not in HYPOTHESIS_STATUSES:
            errors.append(
                f"{tag}: invalid status {status!r} (expected one of {sorted(HYPOTHESIS_STATUSES)})"
            )
        for int_key in ("opened_round", "last_updated_round"):
            v = row.get(int_key)
            if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > round_no:
                errors.append(f"{tag}: {int_key} must be an integer in 1..{round_no}")
        if (
            isinstance(row.get("opened_round"), int)
            and not isinstance(row.get("opened_round"), bool)
            and isinstance(row.get("last_updated_round"), int)
            and not isinstance(row.get("last_updated_round"), bool)
            and row["last_updated_round"] < row["opened_round"]
        ):
            errors.append(
                f"{tag}: last_updated_round ({row['last_updated_round']}) cannot precede opened_round ({row['opened_round']})"
            )
        stmt = row.get("statement")
        if not isinstance(stmt, str) or not stmt.strip():
            errors.append(f"{tag}: statement must be a nonempty string")
        ev = row.get("evidence")
        if not isinstance(ev, list):
            errors.append(f"{tag}: evidence must be a list")
        else:
            for eidx, item in enumerate(ev):
                if not isinstance(item, dict) or not EVIDENCE_ITEM_KEYS <= set(item):
                    errors.append(f"{tag}: evidence[{eidx}] must contain round, labels, n")
                else:
                    if isinstance(item["round"], bool) or not isinstance(item["round"], int):
                        errors.append(f"{tag}: evidence[{eidx}].round must be an int")
                    if not isinstance(item["labels"], list) or not all(
                        isinstance(x, str) for x in item["labels"]
                    ):
                        errors.append(f"{tag}: evidence[{eidx}].labels must be a list of strings")
                    if not isinstance(item["n"], (str, int)) or isinstance(item["n"], bool):
                        errors.append(f"{tag}: evidence[{eidx}].n must be a string or int")
        nxt = row.get("next_test")
        if not isinstance(nxt, str):
            errors.append(f"{tag}: next_test must be a string")
        elif status == "open" and not nxt.strip():
            errors.append(f"{tag}: open hypothesis requires a nonempty next_test")
        if (
            "closed_reason" in row
            and row["closed_reason"] is not None
            and not isinstance(row["closed_reason"], str)
        ):
            errors.append(f"{tag}: closed_reason must be a string")

        if hid in prev_by_id:
            old = prev_by_id[hid]
            if row.get("opened_round") != old.get("opened_round"):
                errors.append(f"{tag}: opened_round cannot change (was {old.get('opened_round')})")
            if old.get("status") == "open" and row.get("last_updated_round") != round_no:
                errors.append(
                    f"{tag}: was open in previous round and must be updated (last_updated_round={round_no})"
                )
        else:
            if row.get("opened_round") != round_no:
                errors.append(f"{tag}: new hypothesis must have opened_round={round_no}")
            if row.get("last_updated_round") != round_no:
                errors.append(f"{tag}: new hypothesis must have last_updated_round={round_no}")

    for hid in sorted(prev_by_id):
        if hid not in curr_by_id:
            errors.append(f"hypothesis {hid}: previously recorded entry cannot be deleted")

    raw_text = json.dumps(current, ensure_ascii=False)
    if dev_prompts:
        for hit in G.special_cases(raw_text, dev_prompts):
            errors.append(f"hypotheses.json contains forbidden dev task reference: {hit}")
    for fid in sorted({str(x) for x in forbidden_ids if x}):
        if fid in raw_text:
            errors.append(f"hypotheses.json contains a forbidden task ID: {fid}")

    has_open = any(isinstance(r, dict) and r.get("status") == "open" for r in current)
    if has_open and handover_text is not None:
        arch = _extract_handover_section(handover_text, "Architecture directions in progress")
        if _is_none_only(arch):
            errors.append(
                'handover "Architecture directions in progress" cannot be "None" while hypotheses.json has open entries'
            )

    return errors
