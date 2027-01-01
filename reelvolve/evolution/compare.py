"""Paired comparisons of repeated development runs."""

from __future__ import annotations

import math
import statistics
from decimal import Decimal

from ..evaluation.config import METRICS, TC_SUBMETRICS
from .selection import PLATFORM
from .selection import parameters as selection_parameters


def _values(rows, metric):
    out = []
    for row in rows:
        cell = (row or {}).get(metric) or {}
        value = cell.get("value")
        if (
            cell.get("status") in ("ok", "undelivered")
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        ):
            out.append(float(value))
    return out


def _is_platform_missing(row):
    return bool(row) and all((row.get(m) or {}).get("status") == PLATFORM for m in METRICS)


def mean_metrics(rows: list[dict]) -> dict:
    """Mean of several runs of one task for TC, MF, AR, VQ (excluding platform-failure runs)."""
    usable = [r for r in rows if r and not _is_platform_missing(r)]
    if not usable:
        return {m: {"value": None, "status": PLATFORM} for m in METRICS} if rows else {}
    out = {}
    for m in METRICS:
        cells = [r.get(m) or {} for r in usable]
        valid = [
            c
            for c in cells
            if c.get("status") in ("ok", "undelivered")
            and isinstance(c.get("value"), (int, float))
            and not isinstance(c.get("value"), bool)
            and math.isfinite(c["value"])
        ]
        if not valid:
            out[m] = dict(cells[0]) if cells and cells[0] else {"value": None, "status": "missing"}
            continue
        status = "undelivered" if all(c["status"] == "undelivered" for c in valid) else "ok"
        out[m] = {"value": statistics.fmean(c["value"] for c in valid), "status": status}
    return out


def _guard_rate_from_rows(guard_rows: list[dict], key: str) -> float | None:
    vals = []
    for g in guard_rows:
        if not isinstance(g, dict):
            continue
        v = g.get(f"{key}_rate", g.get(key))
        if isinstance(v, bool):
            vals.append(1.0 if v else 0.0)
        elif isinstance(v, (int, float)) and math.isfinite(v):
            vals.append(float(v))
    return statistics.fmean(vals) if vals else None


def summarize(
    parent_runs: dict,
    candidate_runs: dict,
    tasks: list[str],
    *,
    parent_tc_submetrics: dict | None = None,
    candidate_tc_submetrics: dict | None = None,
    parent_guards: dict | None = None,
    candidate_guards: dict | None = None,
    task_failures: dict | None = None,
    selection_params: dict | None = None,
) -> dict:
    """Summarize paired absolute score differences (D + TC/MF/AR/VQ + TC_items/TC_cf), paired SE, guards, and failures."""
    params = selection_parameters(selection_params)
    weights = {d: float(Decimal(params["weights"][d])) for d in METRICS}
    parent_tc_submetrics = parent_tc_submetrics or {}
    candidate_tc_submetrics = candidate_tc_submetrics or {}
    parent_guards = parent_guards or {}
    candidate_guards = candidate_guards or {}
    task_failures = task_failures or {}

    per_task, missing = {}, {}
    p_undel_sum = c_undel_sum = 0.0
    p_crit_sum = c_crit_sum = 0.0
    p_ref_sum = c_ref_sum = 0.0
    n_guard_tasks = 0

    for task in tasks:
        p_rows, c_rows = parent_runs.get(task, []), candidate_runs.get(task, [])
        lost = {
            side: sum(_is_platform_missing(r) for r in rows)
            for side, rows in (("parent", p_rows), ("candidate", c_rows))
        }
        p_rows = [r for r in p_rows if not _is_platform_missing(r)]
        c_rows = [r for r in c_rows if not _is_platform_missing(r)]
        if lost["parent"] or lost["candidate"]:
            missing[task] = {k: v for k, v in lost.items() if v}

        row = {"parent_runs": len(p_rows), "candidate_runs": len(c_rows), "metrics": {}}
        for m in METRICS:
            p, c = _values(p_rows, m), _values(c_rows, m)
            if not p or not c:
                row["metrics"][m] = None
                continue
            pm = statistics.fmean(p)
            cm = statistics.fmean(c)
            row["metrics"][m] = {"parent": pm, "candidate": cm, "delta": cm - pm}

        if all(row["metrics"][m] is not None for m in METRICS):
            pd = sum(weights[m] * row["metrics"][m]["parent"] for m in METRICS)
            cd = sum(weights[m] * row["metrics"][m]["candidate"] for m in METRICS)
            row["D"] = {"parent": pd, "candidate": cd, "delta": cd - pd}
        else:
            row["D"] = None

        psub_rows = [r for r in (parent_tc_submetrics.get(task) or []) if isinstance(r, dict)]
        csub_rows = [r for r in (candidate_tc_submetrics.get(task) or []) if isinstance(r, dict)]
        if psub_rows or csub_rows:
            sub_map = {}
            for sk in TC_SUBMETRICS:
                pv, cv = _values(psub_rows, sk), _values(csub_rows, sk)
                if pv and cv:
                    pm, cm = statistics.fmean(pv), statistics.fmean(cv)
                    sub_map[sk] = {"parent": pm, "candidate": cm, "delta": cm - pm}
                else:
                    sub_map[sk] = None
            row["tc_submetrics"] = sub_map

        pg_rows = parent_guards.get(task) or []
        cg_rows = candidate_guards.get(task) or []
        if pg_rows and cg_rows:
            pu = _guard_rate_from_rows(pg_rows, "undelivered")
            cu = _guard_rate_from_rows(cg_rows, "undelivered")
            pc = _guard_rate_from_rows(pg_rows, "critical_unusable")
            cc = _guard_rate_from_rows(cg_rows, "critical_unusable")
            pr = _guard_rate_from_rows(pg_rows, "Ref_Pass")
            cr = _guard_rate_from_rows(cg_rows, "Ref_Pass")
            row["guards"] = {
                "parent": {"undelivered": pu, "critical_unusable": pc, "Ref_Pass": pr},
                "candidate": {"undelivered": cu, "critical_unusable": cc, "Ref_Pass": cr},
            }
            if None not in (pu, cu, pc, cc, pr, cr):
                p_undel_sum += pu
                c_undel_sum += cu
                p_crit_sum += pc
                c_crit_sum += cc
                p_ref_sum += pr
                c_ref_sum += cr
                n_guard_tasks += 1

        if task in task_failures:
            row["failures"] = task_failures[task]

        per_task[task] = row

    def _agg_deltas(deltas: list[float], p_vals: list[float], c_vals: list[float]) -> dict:
        n = len(deltas)
        if n == 0:
            return {
                "n_tasks": 0,
                "parent_mean": None,
                "candidate_mean": None,
                "mean_delta": None,
                "se": None,
                "range_2se": None,
            }
        mean = statistics.fmean(deltas)
        se = statistics.stdev(deltas) / math.sqrt(n) if n > 1 else None
        return {
            "n_tasks": n,
            "parent_mean": statistics.fmean(p_vals),
            "candidate_mean": statistics.fmean(c_vals),
            "mean_delta": mean,
            "se": se,
            "range_2se": [mean - 2 * se, mean + 2 * se] if se is not None else None,
        }

    overall = {}
    d_rows = [r["D"] for r in per_task.values() if r.get("D") is not None]
    overall["D"] = _agg_deltas(
        [x["delta"] for x in d_rows],
        [x["parent"] for x in d_rows],
        [x["candidate"] for x in d_rows],
    )
    for m in METRICS:
        m_rows = [r["metrics"][m] for r in per_task.values() if r["metrics"].get(m) is not None]
        overall[m] = _agg_deltas(
            [x["delta"] for x in m_rows],
            [x["parent"] for x in m_rows],
            [x["candidate"] for x in m_rows],
        )
    for sk in TC_SUBMETRICS:
        s_rows = [
            (r.get("tc_submetrics") or {}).get(sk)
            for r in per_task.values()
            if (r.get("tc_submetrics") or {}).get(sk) is not None
        ]
        if s_rows:
            overall[sk] = _agg_deltas(
                [x["delta"] for x in s_rows],
                [x["parent"] for x in s_rows],
                [x["candidate"] for x in s_rows],
            )

    guards_summary = (
        {
            "n_tasks": n_guard_tasks,
            "undelivered": {
                "parent": round(p_undel_sum, 4),
                "candidate": round(c_undel_sum, 4),
                "delta": round(c_undel_sum - p_undel_sum, 4),
            },
            "critical_unusable": {
                "parent": round(p_crit_sum, 4),
                "candidate": round(c_crit_sum, 4),
                "delta": round(c_crit_sum - p_crit_sum, 4),
            },
            "Ref_Pass": {
                "parent": round(p_ref_sum, 4),
                "candidate": round(c_ref_sum, 4),
                "delta": round(c_ref_sum - p_ref_sum, 4),
            },
        }
        if n_guard_tasks > 0
        else None
    )

    w_str = " / ".join(f"{d} {params['weights'][d]}" for d in METRICS)
    return {
        "tasks_compared": len(tasks),
        "per_task": per_task,
        "overall": overall,
        "guards": guards_summary,
        "platform_missing": missing,
        "weights": dict(params["weights"]),
        "note": (
            "delta = candidate minus parent; each side is the mean of its runs on that task. "
            f"Composite D uses selection weights ({w_str}). "
            "Paired SE = sd(delta_i) / sqrt(n) over tasks. Facts only; no verdict."
        ),
    }
