"""Score validated observations and retain the diagnostics used during improvement."""

from __future__ import annotations

from ..evolution.selection import composite_score, compute_node_coords
from .config import METRICS, TC_SUBMETRICS
from .metrics import score_video

CHANNELS = ("A", "B_prime", "C_prime", "D")


def summarize(rubric: dict, requests: dict, *, delivered: bool = True) -> dict:
    """Missing judge observations remain missing. A known delivery failure scores zero."""
    details = score_video(rubric, *(requests.get(key) for key in CHANNELS), delivered=delivered)
    row = {
        "metrics": {name: details[name] for name in METRICS},
        "tc_submetrics": {name: details[name] for name in (*TC_SUBMETRICS, "Proxy_CF_Share")},
        "guards": {
            name: details[name] for name in ("Ref_Pass", "critical_unusable", "undelivered")
        },
    }
    value = composite_score(row)
    return {**row, "overall": value, "complete": value is not None, "details": details}


def score_observations(rubric: dict, observations: dict, anchors: list[str], has_proxy: bool):
    """Revalidate the four original JSON objects before computing any aggregate."""
    if set(observations) != set(CHANNELS):
        raise ValueError("Provide all four judge responses.")
    from .media import Frame
    from .video_inputs import requests_for

    jobs = requests_for(
        "",
        rubric,
        [None] * len(rubric["references"]),
        None,
        None,
        object() if has_proxy else None,
        [Frame(anchor, i, 0, None) for i, anchor in enumerate(anchors)],
    )
    checked = {}
    for key, (_, _, expected, validate) in jobs.items():
        result = observations[key]
        errors = validate(result, expected)
        if errors:
            raise ValueError(f"Invalid {key} response. " + " | ".join(errors[:5]))
        checked[key] = {"valid": True, "response": result}
    return summarize(rubric, checked)


def aggregate(rows: dict[str, dict]):
    if not rows or any(not r.get("complete") for r in rows.values()):
        raise ValueError("All tasks must have complete scores for aggregation.")
    return compute_node_coords(rows, sorted(rows))
