"""Compare paired results and apply the main and per-metric admission rules."""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from pathlib import Path

from ..evaluation.config import METRICS, TC_SUBMETRICS

POLICY = "absolute_dual_tier"
PLATFORM = "platform_failure"
VALID_STATUS = ("ok", "undelivered")

DEFAULT_WEIGHTS = {"TC": "0.50", "MF": "0.20", "AR": "0.20", "VQ": "0.10"}
DEFAULT_UNDELIVERED_TOLERANCE = 1
DEFAULT_CRITICAL_UNUSABLE_TOLERANCE = 1
DEFAULT_REF_FAIL_TOLERANCE = 2
DEFAULT_DIM_DROP_TOLERANCE = "0.03"
DEFAULT_TC_ITEMS_DROP_TOLERANCE = "0.03"
DEFAULT_FRONTIER_TRADEOFF_FLOOR = "0.020"
DEFAULT_FRONTIER_TC_DROP_TOLERANCE = "0.045"
DEFAULT_FRONTIER_TC_ITEMS_DROP_TOLERANCE = "0.045"
DEFAULT_FRONTIER_DIM_DROP_TOLERANCE = "0.080"
DEFAULT_FRONTIER_MARGIN_SE = "1.5"

DEFAULT_FRONTIER_DIM_SE = {
    "TC": "0.016468",
    "MF": "0.015272",
    "AR": "0.024616",
    "VQ": "0.016698",
}
DEFAULT_MAX_MISSING_TASKS = 1

DECISIONS = ("promote_main", "admit_frontier", "archive")
TIE_EPS = Decimal("1e-12")
GUARD_RULES = (
    "guard_delivery_unusable",
    "guard_ref_pass",
    "guard_dim_floor",
    "guard_tc_items_floor",
)
FAILED_RULES = (
    *GUARD_RULES,
    "overall_tradeoff_floor",
    "frontier_dim_floor",
    "no_frontier_gain",
)
COARSE_LABELS = ("clearly_better", "within_noise", "clearly_worse")
SUMMARY_SCHEMA = "selection-summary/1"
SUMMARY_TOP_KEYS = frozenset(
    {
        "schema",
        "decision",
        "admitted_dims",
        "failed_rule",
        "composite_D",
        "per_metric",
        "tc_submetrics",
        "parent_run",
        "missing_tasks",
    }
)


def _nonneg_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def _nonneg_decimal_str(value, name: str, *, upper: Decimal | None = None) -> str:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a decimal number")
    v = Decimal(str(value))
    if not v.is_finite() or v < 0 or (upper is not None and v > upper):
        raise ValueError(f"{name} out of range: {value!r}")
    return str(v)


def parameters(overrides: dict | None = None) -> dict:
    """Return normalized, JSON-serializable selection parameters (idempotent)."""
    overrides = overrides or {}
    allowed = {
        "policy",
        "weights",
        "undelivered_tolerance",
        "critical_unusable_tolerance",
        "ref_fail_tolerance",
        "dim_drop_tolerance",
        "tc_items_drop_tolerance",
        "frontier_tradeoff_floor",
        "frontier_tc_drop_tolerance",
        "frontier_tc_items_drop_tolerance",
        "frontier_dim_drop_tolerance",
        "frontier_margin_se",
        "frontier_dim_se",
        "max_missing_tasks",
    }
    extra = set(overrides) - allowed
    if extra:
        raise ValueError(f"unknown selection parameter(s): {sorted(extra)}")
    if "policy" in overrides and overrides["policy"] != POLICY:
        raise ValueError(f"unsupported selection policy: {overrides['policy']!r}")
    raw_w = overrides.get("weights") or DEFAULT_WEIGHTS
    if set(raw_w) != set(METRICS):
        raise ValueError(f"selection weights must contain exact keys {list(METRICS)}")
    weights = {m: _nonneg_decimal_str(raw_w[m], f"weights[{m}]", upper=Decimal(1)) for m in METRICS}
    if sum(Decimal(v) for v in weights.values()) != Decimal(1):
        raise ValueError(f"selection weights must sum to 1, got {weights}")
    raw_se = overrides.get("frontier_dim_se") or DEFAULT_FRONTIER_DIM_SE
    if not isinstance(raw_se, dict) or set(raw_se) != set(METRICS):
        raise ValueError(f"frontier_dim_se must contain exact keys {list(METRICS)}")
    frontier_dim_se = {
        m: _nonneg_decimal_str(raw_se[m], f"frontier_dim_se[{m}]", upper=Decimal(1))
        for m in METRICS
    }
    return {
        "policy": POLICY,
        "weights": weights,
        "undelivered_tolerance": _nonneg_int(
            overrides.get("undelivered_tolerance", DEFAULT_UNDELIVERED_TOLERANCE),
            "undelivered_tolerance",
        ),
        "critical_unusable_tolerance": _nonneg_int(
            overrides.get("critical_unusable_tolerance", DEFAULT_CRITICAL_UNUSABLE_TOLERANCE),
            "critical_unusable_tolerance",
        ),
        "ref_fail_tolerance": _nonneg_int(
            overrides.get("ref_fail_tolerance", DEFAULT_REF_FAIL_TOLERANCE),
            "ref_fail_tolerance",
        ),
        "dim_drop_tolerance": _nonneg_decimal_str(
            overrides.get("dim_drop_tolerance", DEFAULT_DIM_DROP_TOLERANCE),
            "dim_drop_tolerance",
            upper=Decimal(1),
        ),
        "tc_items_drop_tolerance": _nonneg_decimal_str(
            overrides.get("tc_items_drop_tolerance", DEFAULT_TC_ITEMS_DROP_TOLERANCE),
            "tc_items_drop_tolerance",
            upper=Decimal(1),
        ),
        "frontier_tradeoff_floor": _nonneg_decimal_str(
            overrides.get("frontier_tradeoff_floor", DEFAULT_FRONTIER_TRADEOFF_FLOOR),
            "frontier_tradeoff_floor",
            upper=Decimal(1),
        ),
        "frontier_tc_drop_tolerance": _nonneg_decimal_str(
            overrides.get("frontier_tc_drop_tolerance", DEFAULT_FRONTIER_TC_DROP_TOLERANCE),
            "frontier_tc_drop_tolerance",
            upper=Decimal(1),
        ),
        "frontier_tc_items_drop_tolerance": _nonneg_decimal_str(
            overrides.get(
                "frontier_tc_items_drop_tolerance", DEFAULT_FRONTIER_TC_ITEMS_DROP_TOLERANCE
            ),
            "frontier_tc_items_drop_tolerance",
            upper=Decimal(1),
        ),
        "frontier_dim_drop_tolerance": _nonneg_decimal_str(
            overrides.get("frontier_dim_drop_tolerance", DEFAULT_FRONTIER_DIM_DROP_TOLERANCE),
            "frontier_dim_drop_tolerance",
            upper=Decimal(1),
        ),
        "frontier_margin_se": _nonneg_decimal_str(
            overrides.get("frontier_margin_se", DEFAULT_FRONTIER_MARGIN_SE),
            "frontier_margin_se",
            upper=Decimal(10),
        ),
        "frontier_dim_se": frontier_dim_se,
        "max_missing_tasks": _nonneg_int(
            overrides.get("max_missing_tasks", DEFAULT_MAX_MISSING_TASKS),
            "max_missing_tasks",
        ),
    }


def frontier_dim_floor_limits(params: dict | None = None) -> dict[str, Decimal]:
    """Asymmetric single-dimension drop floors for Tier B frontier admission (TC stricter to block blind-drop cheats)."""
    p = parameters(params)
    tc_tol = Decimal(p["frontier_tc_drop_tolerance"])
    other_tol = Decimal(p["frontier_dim_drop_tolerance"])
    return {d: (tc_tol if d == "TC" else other_tol) for d in METRICS}


def frontier_min_gains(params: dict | None = None) -> dict[str, Decimal]:
    """Required net lead above max(bar_d, v_main[d]) to enter frontier slot d: alpha * SE_d."""
    p = parameters(params)
    alpha = Decimal(p["frontier_margin_se"])
    return {d: alpha * Decimal(p["frontier_dim_se"][d]) for d in METRICS}


def missing_limit(n_tasks: int, params: dict | None = None) -> int:
    p = parameters(params)
    return int(p["max_missing_tasks"])


def platform_row() -> dict:
    return {m: {"value": None, "status": PLATFORM} for m in METRICS}


def _extract_metrics(entry: dict | None) -> dict:
    if not isinstance(entry, dict):
        return {}
    if isinstance(entry.get("metrics"), dict):
        return entry["metrics"]
    return entry


def _extract_tc_submetrics(entry: dict | None) -> dict:
    """Return dict mapping 'TC_items' / 'TC_cf' to metric cells when present on a task entry."""
    if not isinstance(entry, dict):
        return {}
    out: dict = {}
    sources = [
        entry.get("tc_submetrics"),
        (entry.get("judges") or {}).get("judge") if isinstance(entry.get("judges"), dict) else None,
        entry.get("metrics") if isinstance(entry.get("metrics"), dict) else None,
        entry,
    ]
    for src in sources:
        if not isinstance(src, dict):
            continue
        for k in TC_SUBMETRICS:
            if k in out:
                continue
            val = src.get(k)
            if isinstance(val, dict):
                out[k] = val
            elif isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                out[k] = {"value": float(val), "status": "ok"}
    return out


def _extract_guards(entry: dict | None) -> dict:
    if not isinstance(entry, dict):
        return {}
    if isinstance(entry.get("guards"), dict):
        return entry["guards"]
    m = _extract_metrics(entry)
    undel = any((m.get(k) or {}).get("status") == "undelivered" for k in METRICS)
    return {
        "Ref_Pass": entry.get("Ref_Pass", 0 if undel else 1),
        "critical_unusable": bool(entry.get("critical_unusable", False)),
        "undelivered": bool(entry.get("undelivered", undel)),
    }


def _has_result(entry) -> bool:
    m = _extract_metrics(entry)
    return bool(m) and any(isinstance(m.get(k), dict) for k in METRICS)


def _state(entry) -> str:
    if not _has_result(entry):
        return "absent"
    m = _extract_metrics(entry)
    if all(isinstance(m.get(k), dict) and m[k].get("status") == PLATFORM for k in METRICS):
        return "platform"
    return "scored"


def _valid_cell(cell) -> bool:
    if not isinstance(cell, dict):
        return False
    val = cell.get("value")
    return (
        cell.get("status") in VALID_STATUS
        and isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(val)
        and 0 <= val <= 1
    )


def _guard_rate(guards: dict, key: str) -> Decimal | None:
    """Return per-task numeric rate in [0, 1] supporting both 1-run bool/int and 2-run float/Decimal averages."""
    rate_key = f"{key}_rate"
    if rate_key in guards and guards[rate_key] is not None:
        v = guards[rate_key]
        if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
            return None
        d = Decimal(str(v))
        return d if d.is_finite() and Decimal(0) <= d <= Decimal(1) else None
    v = guards.get(key)
    if v is None:
        return None
    if isinstance(v, bool):
        return Decimal(1) if v else Decimal(0)
    if isinstance(v, (int, float, Decimal)):
        d = Decimal(str(v))
        return d if d.is_finite() and Decimal(0) <= d <= Decimal(1) else None
    return None


def composite_score_decimal(
    metrics: dict, weights: dict[str, str | Decimal] | None = None
) -> Decimal | None:
    """Exact Decimal weighted composite D_i = sum_d w_d * score_{i,d}."""
    m = _extract_metrics(metrics)
    w = weights or DEFAULT_WEIGHTS
    total = Decimal(0)
    for d in METRICS:
        cell = m.get(d)
        if not _valid_cell(cell):
            return None
        total += Decimal(str(w[d])) * Decimal(str(cell["value"]))
    return total


def composite_score(metrics: dict, weights: dict[str, str | Decimal] | None = None) -> float | None:
    val = composite_score_decimal(metrics, weights)
    return float(val) if val is not None else None


def merge_multi_run_scores(runs_list: list[dict[str, dict]], tasks: list[str]) -> dict[str, dict]:
    """Average multiple independent runs (e.g., F0's 2-run selection baseline) into one per-task baseline map.

    Platform-missing runs on a task are skipped if another valid run exists; if all runs of a task
    are platform-missing, that task stays marked platform-missing.
    """
    if not runs_list:
        raise ValueError("runs_list must be non-empty")
    out: dict[str, dict] = {}
    for t in tasks:
        entries = [r.get(t) for r in runs_list if r.get(t) is not None]
        if not entries:
            continue
        valid_entries = [e for e in entries if _state(e) == "scored"]
        if not valid_entries:
            if any(_state(e) == "platform" for e in entries):
                out[t] = {
                    "metrics": platform_row(),
                    "tc_submetrics": {
                        k: {"value": None, "status": PLATFORM} for k in TC_SUBMETRICS
                    },
                    "guards": {"Ref_Pass": None, "critical_unusable": None, "undelivered": False},
                    "runs": 0,
                }
            continue
        k = len(valid_entries)
        metrics_avg: dict[str, dict] = {}
        for d in METRICS:
            cells = [_extract_metrics(e).get(d) for e in valid_entries]
            good = [c for c in cells if _valid_cell(c)]
            if not good:
                metrics_avg[d] = {"value": None, "status": "missing"}
            else:
                mean_d = sum(Decimal(str(c["value"])) for c in good) / Decimal(len(good))
                status = "undelivered" if all(c["status"] == "undelivered" for c in good) else "ok"
                metrics_avg[d] = {"value": float(mean_d), "status": status}
        sub_avg: dict[str, dict] = {}
        for sk in TC_SUBMETRICS:
            scells = [_extract_tc_submetrics(e).get(sk) for e in valid_entries]
            sgood = [c for c in scells if _valid_cell(c)]
            if sk == "TC_items" and len(sgood) != len(scells):
                raise ValueError(f"Missing or invalid TC_items in a scored baseline run for {t}.")
            if sgood:
                smean = sum(Decimal(str(c["value"])) for c in sgood) / Decimal(len(sgood))
                sstatus = (
                    "undelivered" if all(c["status"] == "undelivered" for c in sgood) else "ok"
                )
                sub_avg[sk] = {"value": float(smean), "status": sstatus}
            elif any(c is not None for c in scells):
                sub_avg[sk] = {"value": None, "status": "missing"}
        g_list = [_extract_guards(e) for e in valid_entries]
        undel_vals = [_guard_rate(g, "undelivered") for g in g_list]
        crit_vals = [_guard_rate(g, "critical_unusable") for g in g_list]
        ref_vals = [_guard_rate(g, "Ref_Pass") for g in g_list]
        undel_rate = (
            (sum(undel_vals, Decimal(0)) / Decimal(k))
            if all(x is not None for x in undel_vals)
            else None
        )
        crit_rate = (
            (sum(crit_vals, Decimal(0)) / Decimal(k))
            if all(x is not None for x in crit_vals)
            else None
        )
        ref_rate = (
            (sum(ref_vals, Decimal(0)) / Decimal(k))
            if all(x is not None for x in ref_vals)
            else None
        )
        row_out = {
            "metrics": metrics_avg,
            "guards": {
                "undelivered": bool(undel_rate and undel_rate > 0),
                "undelivered_rate": float(undel_rate) if undel_rate is not None else None,
                "critical_unusable": bool(crit_rate and crit_rate > 0),
                "critical_unusable_rate": float(crit_rate) if crit_rate is not None else None,
                "Ref_Pass": float(ref_rate) if ref_rate is not None else None,
                "Ref_Pass_rate": float(ref_rate) if ref_rate is not None else None,
            },
            "runs": k,
        }
        if sub_avg:
            row_out["tc_submetrics"] = sub_avg
        out[t] = row_out
    return out


def compute_node_coords(
    scores_by_task: dict[str, dict], tasks: list[str], params: dict | None = None
) -> dict:
    """Compute a node's absolute coordinate vector (D, TC, MF, AR, VQ) and guard totals over valid tasks."""
    p = parameters(params)
    w = {d: Decimal(p["weights"][d]) for d in METRICS}
    valid_tasks = [t for t in tasks if _state(scores_by_task.get(t)) == "scored"]
    missing_tasks = [t for t in tasks if _state(scores_by_task.get(t)) == "platform"]
    n = len(valid_tasks)
    if n == 0:
        return {
            "n_tasks": 0,
            "missing_tasks": missing_tasks,
            "D": None,
            "scores": {d: None for d in METRICS},
            "guards": {
                "undelivered": 0.0,
                "critical_unusable": 0.0,
                "Ref_Pass": 0.0,
                "ref_fail": 0.0,
            },
        }
    dim_sums = {d: Decimal(0) for d in METRICS}
    sub_vals = {sk: [] for sk in TC_SUBMETRICS}
    d_sum = Decimal(0)
    undel_sum = crit_sum = ref_pass_sum = Decimal(0)
    for t in valid_tasks:
        m = _extract_metrics(scores_by_task[t])
        sub = _extract_tc_submetrics(scores_by_task[t])
        g = _extract_guards(scores_by_task[t])
        t_d = Decimal(0)
        for d in METRICS:
            v = Decimal(str(m[d]["value"]))
            dim_sums[d] += v
            t_d += w[d] * v
        for sk in TC_SUBMETRICS:
            sc = sub.get(sk)
            if _valid_cell(sc):
                sub_vals[sk].append(Decimal(str(sc["value"])))
        d_sum += t_d
        u = _guard_rate(g, "undelivered")
        c = _guard_rate(g, "critical_unusable")
        r = _guard_rate(g, "Ref_Pass")
        undel_sum += u if u is not None else Decimal(0)
        crit_sum += c if c is not None else Decimal(0)
        ref_pass_sum += r if r is not None else Decimal(0)
    d_mean_exact = d_sum / Decimal(n)
    dim_means_exact = {d: dim_sums[d] / Decimal(n) for d in METRICS}
    out_coords = {
        "n_tasks": n,
        "missing_tasks": missing_tasks,
        "D": float(d_mean_exact),
        "D_exact": str(d_mean_exact),
        "scores": {d: float(dim_means_exact[d]) for d in METRICS},
        "scores_exact": {d: str(dim_means_exact[d]) for d in METRICS},
        "guards": {
            "undelivered": float(undel_sum),
            "critical_unusable": float(crit_sum),
            "Ref_Pass": float(ref_pass_sum),
            "ref_fail": float(Decimal(n) - ref_pass_sum),
        },
    }
    if all(len(sub_vals[sk]) == n for sk in TC_SUBMETRICS):
        sub_means_exact = {sk: sum(sub_vals[sk], Decimal(0)) / Decimal(n) for sk in TC_SUBMETRICS}
        out_coords["tc_submetrics"] = {sk: float(sub_means_exact[sk]) for sk in TC_SUBMETRICS}
        out_coords["tc_submetrics_exact"] = {sk: str(sub_means_exact[sk]) for sk in TC_SUBMETRICS}
    return out_coords


def _mean_sd_se_t(values: list[Decimal]) -> tuple[Decimal, float, float, float, bool]:
    n = len(values)
    mean_d = sum(values, Decimal(0)) / Decimal(n)
    mean_f = float(mean_d)
    if n <= 1:
        return mean_d, 0.0, 0.0, 0.0, True
    floats = [float(x) for x in values]
    var = sum((x - mean_f) ** 2 for x in floats) / (n - 1)
    sd = math.sqrt(var)
    se = sd / math.sqrt(n)
    if se > 0:
        return mean_d, sd, se, mean_f / se, False
    if mean_d > 0:
        return mean_d, 0.0, 0.0, 10.0, True
    if mean_d < 0:
        return mean_d, 0.0, 0.0, -10.0, True
    return mean_d, 0.0, 0.0, 0.0, True


def check_common_guards(
    main_abs: dict, cand_abs: dict, paired_tasks: list[str], params: dict
) -> dict:
    """Evaluate admission guards on tasks scored for both programs."""
    p = parameters(params)
    n = len(paired_tasks)
    if n == 0:
        return {
            "status": "incomplete",
            "passed": False,
            "failed_rule": None,
            "invalid": ["no paired tasks"],
        }

    main_undel = cand_undel = Decimal(0)
    main_crit = cand_crit = Decimal(0)
    main_ref_pass = cand_ref_pass = Decimal(0)
    main_dims = {d: [] for d in METRICS}
    cand_dims = {d: [] for d in METRICS}
    main_tc_items: list[Decimal] = []
    cand_tc_items: list[Decimal] = []
    invalid = []

    for t in paired_tasks:
        mm, cm = _extract_metrics(main_abs[t]), _extract_metrics(cand_abs[t])
        msub, csub = _extract_tc_submetrics(main_abs[t]), _extract_tc_submetrics(cand_abs[t])
        mg, cg = _extract_guards(main_abs[t]), _extract_guards(cand_abs[t])
        bad_row = False
        for d in METRICS:
            if not (_valid_cell(mm.get(d)) and _valid_cell(cm.get(d))):
                invalid.append({"task": t, "metric": d})
                bad_row = True
        if not (_valid_cell(msub.get("TC_items")) and _valid_cell(csub.get("TC_items"))):
            invalid.append({"task": t, "metric": "TC_items"})
            bad_row = True
        mu, cu = _guard_rate(mg, "undelivered"), _guard_rate(cg, "undelivered")
        mc, cc = _guard_rate(mg, "critical_unusable"), _guard_rate(cg, "critical_unusable")
        mr, cr = _guard_rate(mg, "Ref_Pass"), _guard_rate(cg, "Ref_Pass")
        if None in (mu, cu, mc, cc, mr, cr):
            invalid.append({"task": t, "metric": "guards"})
            bad_row = True
        if bad_row:
            continue
        main_undel += mu
        cand_undel += cu
        main_crit += mc
        cand_crit += cc
        main_ref_pass += mr
        cand_ref_pass += cr
        for d in METRICS:
            main_dims[d].append(Decimal(str(mm[d]["value"])))
            cand_dims[d].append(Decimal(str(cm[d]["value"])))
        main_tc_items.append(Decimal(str(msub["TC_items"]["value"])))
        cand_tc_items.append(Decimal(str(csub["TC_items"]["value"])))

    if invalid:
        return {"status": "incomplete", "passed": False, "failed_rule": None, "invalid": invalid}

    undel_tol = Decimal(p["undelivered_tolerance"])
    crit_tol = Decimal(p["critical_unusable_tolerance"])
    ref_tol = Decimal(p["ref_fail_tolerance"])
    dim_drop_tol = Decimal(p["dim_drop_tolerance"])
    tc_items_drop_tol = Decimal(p["tc_items_drop_tolerance"])

    undel_inc = cand_undel - main_undel
    crit_inc = cand_crit - main_crit
    g_undel = undel_inc <= undel_tol
    g_crit = crit_inc <= crit_tol
    g_delivery = g_undel and g_crit

    ref_delta = cand_ref_pass - main_ref_pass
    main_ref_fail = Decimal(n) - main_ref_pass
    cand_ref_fail = Decimal(n) - cand_ref_pass
    g_ref = ref_delta >= -ref_tol

    dim_deltas_d: dict[str, Decimal] = {}
    dim_means_main: dict[str, Decimal] = {}
    dim_means_cand: dict[str, Decimal] = {}
    failed_dims: dict[str, float] = {}
    for d in METRICS:
        m_mean = sum(main_dims[d], Decimal(0)) / Decimal(n)
        c_mean = sum(cand_dims[d], Decimal(0)) / Decimal(n)
        diff = c_mean - m_mean
        dim_means_main[d] = m_mean
        dim_means_cand[d] = c_mean
        dim_deltas_d[d] = diff
        if diff < -dim_drop_tol - TIE_EPS:
            failed_dims[d] = round(float(diff), 6)
    g_dim = not failed_dims

    tci_m = sum(main_tc_items, Decimal(0)) / Decimal(n)
    tci_c = sum(cand_tc_items, Decimal(0)) / Decimal(n)
    tci_diff = tci_c - tci_m
    g_tci = tci_diff >= (-tc_items_drop_tol - TIE_EPS)
    tc_items_floor_rec = {
        "status": "ok",
        "tolerance": float(tc_items_drop_tol),
        "main_mean": float(tci_m),
        "candidate_mean": float(tci_c),
        "delta": float(tci_diff),
        "delta_exact": str(tci_diff),
        "passed": g_tci,
    }

    failed_rule = None
    if not g_delivery:
        failed_rule = "guard_delivery_unusable"
    elif not g_ref:
        failed_rule = "guard_ref_pass"
    elif not g_dim:
        failed_rule = "guard_dim_floor"
    elif not g_tci:
        failed_rule = "guard_tc_items_floor"

    return {
        "status": "ok",
        "passed": failed_rule is None,
        "failed_rule": failed_rule,
        "delivery_unusable": {
            "undelivered_main": float(main_undel),
            "undelivered_candidate": float(cand_undel),
            "undelivered_increase": float(undel_inc),
            "undelivered_tolerance": int(p["undelivered_tolerance"]),
            "undelivered_passed": g_undel,
            "critical_unusable_main": float(main_crit),
            "critical_unusable_candidate": float(cand_crit),
            "critical_unusable_increase": float(crit_inc),
            "critical_unusable_tolerance": int(p["critical_unusable_tolerance"]),
            "critical_unusable_passed": g_crit,
            "passed": g_delivery,
        },
        "ref_pass": {
            "main_pass": float(main_ref_pass),
            "candidate_pass": float(cand_ref_pass),
            "delta_pass": float(ref_delta),
            "main_fail": float(main_ref_fail),
            "candidate_fail": float(cand_ref_fail),
            "net_fail_increase": float(cand_ref_fail - main_ref_fail),
            "tolerance": int(p["ref_fail_tolerance"]),
            "passed": g_ref,
        },
        "dim_floor": {
            "tolerance": float(dim_drop_tol),
            "deltas": {d: float(dim_deltas_d[d]) for d in METRICS},
            "main_means": {d: float(dim_means_main[d]) for d in METRICS},
            "candidate_means": {d: float(dim_means_cand[d]) for d in METRICS},
            "failed_dims": failed_dims,
            "passed": g_dim,
        },
        "tc_items_floor": tc_items_floor_rec,
        "invalid": [],
    }


def paired_absolute_stats(
    main_abs: dict, cand_abs: dict, paired_tasks: list[str], params: dict
) -> dict:
    """Compute exact Decimal means and per-task paired SE = sd(delta_i)/sqrt(n) for D and TC/MF/AR/VQ."""
    p = parameters(params)
    w = {d: Decimal(p["weights"][d]) for d in METRICS}
    n = len(paired_tasks)
    if n == 0:
        return {"status": "incomplete", "n": 0}

    dim_main: dict[str, list[Decimal]] = {d: [] for d in METRICS}
    dim_cand: dict[str, list[Decimal]] = {d: [] for d in METRICS}
    dim_diffs: dict[str, list[Decimal]] = {d: [] for d in METRICS}
    sub_main: dict[str, list[Decimal]] = {sk: [] for sk in TC_SUBMETRICS}
    sub_cand: dict[str, list[Decimal]] = {sk: [] for sk in TC_SUBMETRICS}
    sub_diffs: dict[str, list[Decimal]] = {sk: [] for sk in TC_SUBMETRICS}
    d_main_list: list[Decimal] = []
    d_cand_list: list[Decimal] = []
    d_diffs: list[Decimal] = []
    per_task_D: dict[str, dict] = {}

    for t in paired_tasks:
        mm, cm = _extract_metrics(main_abs[t]), _extract_metrics(cand_abs[t])
        msub, csub = _extract_tc_submetrics(main_abs[t]), _extract_tc_submetrics(cand_abs[t])
        tm_d = Decimal(0)
        tc_d = Decimal(0)
        for d in METRICS:
            mv = Decimal(str(mm[d]["value"]))
            cv = Decimal(str(cm[d]["value"]))
            dim_main[d].append(mv)
            dim_cand[d].append(cv)
            dim_diffs[d].append(cv - mv)
            tm_d += w[d] * mv
            tc_d += w[d] * cv
        for sk in TC_SUBMETRICS:
            if _valid_cell(msub.get(sk)) and _valid_cell(csub.get(sk)):
                smv = Decimal(str(msub[sk]["value"]))
                scv = Decimal(str(csub[sk]["value"]))
                sub_main[sk].append(smv)
                sub_cand[sk].append(scv)
                sub_diffs[sk].append(scv - smv)
        d_main_list.append(tm_d)
        d_cand_list.append(tc_d)
        d_diffs.append(tc_d - tm_d)
        per_task_D[t] = {"main": float(tm_d), "candidate": float(tc_d), "delta": float(tc_d - tm_d)}

    dm_mean = sum(d_main_list, Decimal(0)) / Decimal(n)
    dc_mean = sum(d_cand_list, Decimal(0)) / Decimal(n)
    d_delta_d, d_sd, d_se, d_t, d_se_zero = _mean_sd_se_t(d_diffs)

    per_metric = {}
    main_means_d: dict[str, Decimal] = {}
    cand_means_d: dict[str, Decimal] = {}
    for d in METRICS:
        mm_d = sum(dim_main[d], Decimal(0)) / Decimal(n)
        cm_d = sum(dim_cand[d], Decimal(0)) / Decimal(n)
        main_means_d[d] = mm_d
        cand_means_d[d] = cm_d
        delta_d, sd, se, t_val, se_zero = _mean_sd_se_t(dim_diffs[d])
        per_metric[d] = {
            "main_mean": float(mm_d),
            "candidate_mean": float(cm_d),
            "delta": float(delta_d),
            "sd": sd,
            "se": se,
            "t": t_val,
            "se_zero": se_zero,
        }

    tc_sub_stats: dict[str, dict] = {}
    sub_main_means_d: dict[str, Decimal] = {}
    sub_cand_means_d: dict[str, Decimal] = {}
    for sk in TC_SUBMETRICS:
        if len(sub_diffs[sk]) == n:
            smm_d = sum(sub_main[sk], Decimal(0)) / Decimal(n)
            scm_d = sum(sub_cand[sk], Decimal(0)) / Decimal(n)
            sub_main_means_d[sk] = smm_d
            sub_cand_means_d[sk] = scm_d
            sdelta_d, ssd, sse, st_val, sse_zero = _mean_sd_se_t(sub_diffs[sk])
            tc_sub_stats[sk] = {
                "main_mean": float(smm_d),
                "candidate_mean": float(scm_d),
                "delta": float(sdelta_d),
                "sd": ssd,
                "se": sse,
                "t": st_val,
                "se_zero": sse_zero,
            }

    return {
        "status": "ok",
        "n": n,
        "composite_D": {
            "main_mean": float(dm_mean),
            "candidate_mean": float(dc_mean),
            "delta": float(d_delta_d),
            "sd": d_sd,
            "se": d_se,
            "t": d_t,
            "se_zero": d_se_zero,
        },
        "per_metric": per_metric,
        "tc_submetrics": tc_sub_stats if tc_sub_stats else None,
        "per_task_D": per_task_D,
        "_exact": {
            "D_main": dm_mean,
            "D_cand": dc_mean,
            "main_means": main_means_d,
            "cand_means": cand_means_d,
            "sub_main_means": sub_main_means_d,
            "sub_cand_means": sub_cand_means_d,
        },
    }


def decide(
    main_abs: dict,
    candidate_abs: dict,
    *,
    tasks: list[str],
    frontier_bars: dict[str, float | Decimal | str | None] | None = None,
    params: dict | None = None,
) -> dict:
    """Absolute-score dual-tier DAG admission decision.

    Parameters
    ----------
    main_abs:
        Current global leader `v_main` per-task scores (`n00=F0` 2-run mean; later leaders 1-run).
    candidate_abs:
        Candidate per-task scores (1-run).
    tasks:
        Registered selection task IDs (distinct).
    frontier_bars:
        Optional mapping `{dim: score_bar}` for active frontier slots. When a slot is empty (`None`)
        or omitted, its bar defaults to `v_main`'s score on that dimension (empty slot held by `v_main`).
    params:
        Optional normalized selection parameter overrides.
    """
    if len(set(tasks)) != len(tasks):
        raise ValueError("tasks must contain distinct task ids")
    tasks = sorted(tasks)
    p = parameters(params)
    limit = missing_limit(len(tasks), p)

    fp_inputs = {
        "policy": POLICY,
        "parameters": p,
        "tasks": tasks,
        "main": {t: main_abs.get(t) for t in tasks},
        "candidate": {t: candidate_abs.get(t) for t in tasks},
        "frontier_bars": {
            d: (
                str(Decimal(str(frontier_bars[d])))
                if frontier_bars and frontier_bars.get(d) is not None
                else None
            )
            for d in METRICS
        },
    }
    fingerprint = hashlib.sha256(
        json.dumps(fp_inputs, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()

    out = {
        "decision": "incomplete",
        "admitted_dims": [],
        "failed_rule": None,
        "failed_dims": {},
        "policy": POLICY,
        "parameters": p,
        "tasks": tasks,
        "input_sha256": fingerprint,
        "reason": None,
        "reason_code": None,
        "missing_limit": limit,
        "missing_tasks": {"main": [], "candidate": []},
        "platform_missing": {"main": [], "candidate": []},
        "parent_missing_count": 0,
        "guards": None,
        "stats": None,
        "main_coords": None,
        "candidate_coords": None,
        "frontier_bars": {},
    }
    if not tasks:
        out.update(reason="no registered selection tasks", reason_code="no_tasks")
        return out

    state_m = {t: _state(main_abs.get(t)) for t in tasks}
    state_c = {t: _state(candidate_abs.get(t)) for t in tasks}
    out["missing_tasks"]["main"] = [t for t in tasks if state_m[t] == "absent"]
    out["missing_tasks"]["candidate"] = [t for t in tasks if state_c[t] == "absent"]
    out["platform_missing"]["main"] = [t for t in tasks if state_m[t] == "platform"]
    out["platform_missing"]["candidate"] = [t for t in tasks if state_c[t] == "platform"]
    if out["missing_tasks"]["main"] or out["missing_tasks"]["candidate"]:
        out.update(reason="registered task results are missing", reason_code="results_missing")
        return out

    missing = sorted({t for t in tasks if state_m[t] == "platform" or state_c[t] == "platform"})
    out["parent_missing_count"] = len(missing)
    if len(missing) > limit:
        out.update(
            reason=f"{len(missing)} tasks have no video due to a video service failure; limit is {limit}",
            reason_code="too_many_platform_failures",
        )
        return out

    paired = [t for t in tasks if t not in missing]
    guards = check_common_guards(main_abs, candidate_abs, paired, p)
    out["guards"] = guards
    if guards["status"] != "ok":
        reason = "incomplete guard metrics"
        if any(
            isinstance(item, dict) and item["metric"] == "TC_items" for item in guards["invalid"]
        ):
            reason = "missing or invalid TC_items on paired tasks"
        out.update(reason=reason, reason_code="incomplete_scores")
        return out

    raw_stats = paired_absolute_stats(main_abs, candidate_abs, paired, p)
    exact = raw_stats.pop("_exact")
    out["stats"] = raw_stats
    out["main_coords"] = compute_node_coords(main_abs, tasks, p)
    out["candidate_coords"] = compute_node_coords(candidate_abs, tasks, p)

    eff_bars_d: dict[str, Decimal] = {}
    for d in METRICS:
        if frontier_bars and frontier_bars.get(d) is not None:
            eff_bars_d[d] = Decimal(str(frontier_bars[d]))
        else:
            eff_bars_d[d] = exact["main_means"][d]
    out["frontier_bars"] = {d: float(eff_bars_d[d]) for d in METRICS}

    vital_failed = None
    if not guards["delivery_unusable"]["passed"]:
        vital_failed = "guard_delivery_unusable"
    elif not guards["ref_pass"]["passed"]:
        vital_failed = "guard_ref_pass"
    if vital_failed is not None:
        out.update(
            decision="archive",
            admitted_dims=[],
            failed_rule=vital_failed,
            failed_dims=dict(guards["dim_floor"]["failed_dims"]),
            reason_code=vital_failed,
        )
        return out

    d_main = exact["D_main"]
    d_cand = exact["D_cand"]
    main_dim_ok = guards["dim_floor"]["passed"]
    main_tc_items_ok = guards["tc_items_floor"]["passed"]
    if main_dim_ok and main_tc_items_ok and d_cand > d_main + TIE_EPS:
        out.update(decision="promote_main", admitted_dims=[], failed_rule=None, reason_code=None)
        return out

    tradeoff_floor = Decimal(p["frontier_tradeoff_floor"])
    if d_cand < d_main - tradeoff_floor - TIE_EPS:
        fd = dict(guards["dim_floor"]["failed_dims"])
        if not main_tc_items_ok and guards["tc_items_floor"].get("delta") is not None:
            fd["TC_items"] = round(float(guards["tc_items_floor"]["delta"]), 6)
        out.update(
            decision="archive",
            admitted_dims=[],
            failed_rule="overall_tradeoff_floor",
            failed_dims=fd,
            reason_code="overall_tradeoff_floor",
        )
        return out

    f_limits = frontier_dim_floor_limits(p)
    frontier_failed_dims: dict[str, float] = {}
    for d in METRICS:
        diff = exact["cand_means"][d] - exact["main_means"][d]
        if diff < -f_limits[d] - TIE_EPS:
            frontier_failed_dims[d] = round(float(diff), 6)
    if frontier_failed_dims:
        out.update(
            decision="archive",
            admitted_dims=[],
            failed_rule="frontier_dim_floor",
            failed_dims=frontier_failed_dims,
            reason_code="frontier_dim_floor",
        )
        return out

    tci_frontier_tol = Decimal(p["frontier_tc_items_drop_tolerance"])
    if guards["tc_items_floor"].get("status") == "ok":
        tci_diff_exact = Decimal(guards["tc_items_floor"]["delta_exact"])
        if tci_diff_exact < -tci_frontier_tol - TIE_EPS:
            out.update(
                decision="archive",
                admitted_dims=[],
                failed_rule="guard_tc_items_floor",
                failed_dims={"TC_items": round(float(tci_diff_exact), 6)},
                reason_code="guard_tc_items_floor",
            )
            return out

    min_gains = frontier_min_gains(p)
    out["frontier_min_gains"] = {d: float(min_gains[d]) for d in METRICS}
    admitted = []
    for d in METRICS:
        anchor = max(eff_bars_d[d], exact["main_means"][d])
        req = min_gains[d]
        if req > 0:
            ok_d = exact["cand_means"][d] >= anchor + req - TIE_EPS
        else:
            ok_d = exact["cand_means"][d] > anchor + TIE_EPS
        if ok_d:
            admitted.append(d)
    if admitted:
        out.update(
            decision="admit_frontier", admitted_dims=admitted, failed_rule=None, reason_code=None
        )
        return out

    fd = dict(guards["dim_floor"]["failed_dims"])
    if not main_tc_items_ok and guards["tc_items_floor"].get("delta") is not None:
        fd["TC_items"] = round(float(guards["tc_items_floor"]["delta"]), 6)
    if not main_dim_ok and d_cand > d_main + TIE_EPS:
        fr = "guard_dim_floor"
    elif not main_tc_items_ok and d_cand > d_main + TIE_EPS:
        fr = "guard_tc_items_floor"
    else:
        fr = "no_frontier_gain"
    out.update(
        decision="archive",
        admitted_dims=[],
        failed_rule=fr,
        failed_dims=fd,
        reason_code=fr,
    )
    return out


def _round_half(x: float) -> float:
    if not math.isfinite(x):
        return 0.0
    v = round(x * 2.0) / 2.0
    return 0.0 if v == 0.0 else v


def _coarse_entry(raw_se: float) -> dict:
    if not math.isfinite(raw_se):
        raw_se = 0.0
    if raw_se >= 2.0:
        label = "clearly_better"
    elif raw_se <= -2.0:
        label = "clearly_worse"
    else:
        label = "within_noise"
    return {"label": label, "se_units": _round_half(raw_se)}


def coarse_summary(decision: dict, *, parent_run: dict, earlier: list[dict] = ()) -> dict:
    """Build the frozen coarse selection summary shown to M (no raw means, no per-task info, no task IDs)."""
    dec = decision.get("decision")
    if dec not in DECISIONS:
        raise ValueError(f"coarse_summary requires decision in {DECISIONS}, got {dec!r}")
    admitted_dims = list(decision.get("admitted_dims") or []) if dec == "admit_frontier" else []
    if dec == "admit_frontier" and (
        not admitted_dims or any(d not in METRICS for d in admitted_dims)
    ):
        raise ValueError(
            f"admit_frontier requires valid non-empty admitted_dims, got {admitted_dims!r}"
        )
    failed_rule = None if dec != "archive" else decision.get("failed_rule")
    if dec == "archive" and failed_rule not in FAILED_RULES:
        raise ValueError(f"invalid failed_rule for archive: {failed_rule!r}")

    stats = decision.get("stats")
    if isinstance(stats, dict) and stats.get("status") == "ok":
        comp = _coarse_entry(float(stats["composite_D"]["t"]))
        per_metric = {d: _coarse_entry(float(stats["per_metric"][d]["t"])) for d in METRICS}
        raw_sub = stats.get("tc_submetrics") or {}
        if all(isinstance(raw_sub.get(sk), dict) and "t" in raw_sub[sk] for sk in TC_SUBMETRICS):
            tc_sub_coarse = {sk: _coarse_entry(float(raw_sub[sk]["t"])) for sk in TC_SUBMETRICS}
        else:
            tc_sub_coarse = None
    else:
        comp = {"label": "within_noise", "se_units": 0.0}
        per_metric = {d: {"label": "within_noise", "se_units": 0.0} for d in METRICS}
        tc_sub_coarse = None

    run_id = str((parent_run or {}).get("id") or "").strip()
    if not run_id:
        raise ValueError("parent_run.id is required")

    shared: list[int] = []
    for rec in earlier or ():
        prev_sum = (rec.get("decision") or {}).get("summary") or {}
        prev_id = (prev_sum.get("parent_run") or {}).get("id")
        if prev_id == run_id and isinstance(rec.get("round"), int):
            shared.append(rec["round"])
    shared = sorted(set(shared))

    summary = {
        "schema": SUMMARY_SCHEMA,
        "decision": dec,
        "admitted_dims": admitted_dims,
        "failed_rule": failed_rule,
        "composite_D": comp,
        "per_metric": per_metric,
        "tc_submetrics": tc_sub_coarse,
        "parent_run": {"id": run_id, "shared_with_rounds": shared},
        "missing_tasks": int(decision.get("parent_missing_count", 0)),
    }
    validate_coarse_summary(summary)
    return summary


def _check_coarse_cell(cell, name: str) -> None:
    if not isinstance(cell, dict) or set(cell.keys()) != {"label", "se_units"}:
        raise ValueError(f"{name} must have exact keys label and se_units")
    if cell["label"] not in COARSE_LABELS:
        raise ValueError(f"{name}.label invalid: {cell['label']!r}")
    val = cell["se_units"]
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"{name}.se_units must be finite number")
    if abs(val * 2 - round(val * 2)) > 1e-9:
        raise ValueError(f"{name}.se_units must be a multiple of 0.5, got {val!r}")


def validate_coarse_summary(summary: dict, *, selection_ids=(), forbidden_ids=()) -> None:
    """Strictly validate coarse selection summary keys, rounding, enums, and zero task-ID leakage."""
    if not isinstance(summary, dict) or set(summary.keys()) != SUMMARY_TOP_KEYS:
        raise ValueError(f"selection summary must have exact top keys {sorted(SUMMARY_TOP_KEYS)}")
    if summary["schema"] != SUMMARY_SCHEMA:
        raise ValueError(f"selection summary schema must be {SUMMARY_SCHEMA}")
    dec = summary["decision"]
    if dec not in DECISIONS:
        raise ValueError(f"invalid decision: {dec!r}")
    admitted = summary["admitted_dims"]
    if (
        not isinstance(admitted, list)
        or any(d not in METRICS for d in admitted)
        or len(set(admitted)) != len(admitted)
    ):
        raise ValueError(f"invalid admitted_dims: {admitted!r}")
    if dec == "admit_frontier" and not admitted:
        raise ValueError("admit_frontier summary must list at least one admitted dimension")
    if dec != "admit_frontier" and admitted:
        raise ValueError(f"{dec} summary must have empty admitted_dims")
    fr = summary["failed_rule"]
    if dec != "archive" and fr is not None:
        raise ValueError(f"{dec} summary must have failed_rule=None")
    if dec == "archive" and fr not in FAILED_RULES:
        raise ValueError(f"archive summary has invalid failed_rule: {fr!r}")
    _check_coarse_cell(summary["composite_D"], "composite_D")
    pm = summary["per_metric"]
    if not isinstance(pm, dict) or set(pm.keys()) != set(METRICS):
        raise ValueError(f"per_metric must have exact keys {list(METRICS)}")
    for m in METRICS:
        _check_coarse_cell(pm[m], f"per_metric.{m}")
    tsub = summary["tc_submetrics"]
    if tsub is not None:
        if not isinstance(tsub, dict) or set(tsub.keys()) != set(TC_SUBMETRICS):
            raise ValueError(f"tc_submetrics must be null or have exact keys {list(TC_SUBMETRICS)}")
        for sk in TC_SUBMETRICS:
            _check_coarse_cell(tsub[sk], f"tc_submetrics.{sk}")
    pr = summary["parent_run"]
    if not isinstance(pr, dict) or set(pr.keys()) != {"id", "shared_with_rounds"}:
        raise ValueError("parent_run must have exact keys id and shared_with_rounds")
    if not isinstance(pr["id"], str) or not pr["id"].strip():
        raise ValueError("parent_run.id must be a nonempty string")
    if not isinstance(pr["shared_with_rounds"], list) or any(
        isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in pr["shared_with_rounds"]
    ):
        raise ValueError("parent_run.shared_with_rounds must be a list of positive integers")
    mt = summary["missing_tasks"]
    if isinstance(mt, bool) or not isinstance(mt, int) or mt < 0:
        raise ValueError("missing_tasks must be a nonnegative integer")
    encoded = json.dumps(summary, ensure_ascii=False, sort_keys=True)
    for bad in (*selection_ids, *forbidden_ids):
        if bad and str(bad) in encoded:
            raise ValueError(f"selection/forbidden task id leaked into selection summary: {bad}")


def selection_summary_spec() -> dict:
    """Frozen registration spec for coarse_summary."""
    self_path = Path(__file__).resolve()
    return {
        "schema": SUMMARY_SCHEMA,
        "top_fields": sorted(SUMMARY_TOP_KEYS),
        "decisions": list(DECISIONS),
        "metrics": list(METRICS),
        "tc_submetrics": list(TC_SUBMETRICS),
        "failed_rules": list(FAILED_RULES),
        "label_thresholds_se": {"clearly_better": 2.0, "clearly_worse": -2.0},
        "se_rounding_step": 0.5,
        "selection_py_sha256": hashlib.sha256(self_path.read_bytes()).hexdigest(),
    }
