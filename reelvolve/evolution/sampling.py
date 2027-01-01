"""Deterministic, difficulty-stratified development sampling."""

from __future__ import annotations

import collections
import copy
import hashlib
import math
from decimal import Decimal

SEED = "reelvolve"
DEFAULT_TIER_QUOTA = {"hard": 4, "medium": 3, "easy": 1}
TIERS = ("hard", "medium", "easy")
DEMOTION_THRESHOLDS = {"TC": 0.95, "MF": 0.70, "AR": 0.75, "min_runs": 2}


def key(*parts) -> str:
    """Deterministic pseudo-random order key."""
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _metric_val(row: dict, m: str) -> float | None:
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else row
    cell = metrics.get(m)
    if isinstance(cell, dict):
        if cell.get("status") not in ("ok", "undelivered"):
            return None
        val = cell.get("value")
    else:
        val = cell
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return float(val)
    return None


def difficulty_score(runs: list[dict]) -> dict:
    """Compute D_i = 0.5 * mean(TC_i) + 0.5 * mean(MF_i) over valid F0 runs of one task."""
    tcs = [v for r in runs if (v := _metric_val(r, "TC")) is not None]
    mfs = [v for r in runs if (v := _metric_val(r, "MF")) is not None]
    if not tcs or not mfs:
        raise ValueError("difficulty_score requires at least one valid TC and MF run")
    tc_mean = sum(Decimal(str(x)) for x in tcs) / Decimal(len(tcs))
    mf_mean = sum(Decimal(str(x)) for x in mfs) / Decimal(len(mfs))
    d_val = Decimal("0.5") * tc_mean + Decimal("0.5") * mf_mean
    return {
        "TC_mean": float(tc_mean),
        "MF_mean": float(mf_mean),
        "D": float(d_val),
        "n_tc": len(tcs),
        "n_mf": len(mfs),
    }


def classify_tier(d_score: float, cutoffs: dict) -> str:
    """Assign a newly added dev task to hard / medium / easy using frozen cutoffs."""
    if d_score <= float(cutoffs["hard_max"]):
        return "hard"
    if d_score <= float(cutoffs["medium_max"]):
        return "medium"
    return "easy"


def build_tier_state(
    dev_ids: list[str],
    f0_runs_by_task: dict[str, list[dict]],
    *,
    seed: str = SEED,
    quota: dict[str, int] | None = None,
    excluded_ids: list[str] = (),
    demoted_to_easy_ids: list[str] = (),
) -> dict:
    """Partition dev pool into equal-frequency hard / medium / easy tiers by F0 D_i = 0.5*TC + 0.5*MF.

    ``excluded_ids`` removes excluded tasks from the active dev pool.
    ``demoted_to_easy_ids`` moves selected tasks into the easy tier.
    """
    excluded = set(excluded_ids)
    demoted_manual = set(demoted_to_easy_ids)
    active = [tid for tid in dev_ids if tid not in excluded]
    if len(set(active)) != len(active):
        raise ValueError("duplicate task ids in dev_ids")
    if len(active) < 3:
        raise ValueError("need at least 3 active development tasks to build 3 difficulty tiers")

    scores = {}
    for tid in active:
        if tid not in f0_runs_by_task or not f0_runs_by_task[tid]:
            raise ValueError(f"missing F0 runs for dev task {tid}")
        scores[tid] = difficulty_score(f0_runs_by_task[tid])

    ordered = sorted(active, key=lambda tid: (scores[tid]["D"], key(seed, "tier", tid)))
    n = len(ordered)
    n_hard = n // 3
    n_easy = n // 3
    n_medium = n - n_hard - n_easy

    hard_list = ordered[:n_hard]
    med_list = ordered[n_hard : n_hard + n_medium]
    easy_list = ordered[n_hard + n_medium :]

    hard_max = scores[hard_list[-1]]["D"] if hard_list else 0.0
    medium_max = scores[med_list[-1]]["D"] if med_list else hard_max

    tiers = {}
    for tid in hard_list:
        tiers[tid] = "easy" if tid in demoted_manual else "hard"
    for tid in med_list:
        tiers[tid] = "easy" if tid in demoted_manual else "medium"
    for tid in easy_list:
        tiers[tid] = "easy"

    q = dict(DEFAULT_TIER_QUOTA if quota is None else quota)
    if set(q) != set(TIERS) or any(
        not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in q.values()
    ):
        raise ValueError("quota must map hard/medium/easy to nonnegative integers")

    return {
        "schema": "reelvolve/1",
        "seed": seed,
        "quota": q,
        "cutoffs": {"hard_max": hard_max, "medium_max": medium_max},
        "scores": scores,
        "tiers": tiers,
        "initial_tiers": dict(tiers),
        "excluded_ids": sorted(excluded),
        "manual_demotions": sorted(demoted_manual & set(active)),
        "uses": {tid: 0 for tid in active},
        "demotions": [],
        "history": [],
    }


def add_dev_task_to_tier_state(tier_state: dict, task_id: str, f0_runs: list[dict]) -> dict:
    """Assign a newly added manual dev task using the frozen cutoffs without shifting existing tasks."""
    state = copy.deepcopy(tier_state)
    if task_id in state["tiers"]:
        raise ValueError(f"task {task_id} is already in tier state")
    sc = difficulty_score(f0_runs)
    tier = classify_tier(sc["D"], state["cutoffs"])
    state["scores"][task_id] = sc
    state["tiers"][task_id] = tier
    state["uses"][task_id] = 0
    return state


def draw_round(
    tier_state: dict, round_no: int, *, quota: dict[str, int] | None = None
) -> tuple[list[str], dict]:
    """Draw one round of development tasks according to tier quota (default hard 4 / medium 3 / easy 1).

    Least-used tasks within each tier are selected first; ties are broken by sha256(seed|round|r|id).
    Never picks duplicates. If a tier runs short of its quota (e.g. after demotions), remaining slots
    spill deterministically to fallback tiers so the round retains its full target size.

    Optional spatial-stratum quota: when ``tier_state`` carries ``spatial_ids`` together with
    ``spatial_quota_schedule`` (list of per-tier spatial counts cycling by round) or ``spatial_tier_quota``
    (fixed per-tier spatial counts), each tier splits its slots between spatial and non-spatial tasks
    while keeping dynamic demotions and deterministic fallback intact.
    """
    state = copy.deepcopy(tier_state)
    seed = state.get("seed", SEED)
    q = dict(quota if quota is not None else state.get("quota", DEFAULT_TIER_QUOTA))
    target_total = sum(q.values())
    all_ids = sorted(state["tiers"].keys())
    if target_total > len(all_ids):
        raise ValueError(f"round quota {target_total} exceeds active dev pool size {len(all_ids)}")

    uses = collections.Counter(state.get("uses", {}))
    last_used: dict[str, int] = {}
    for entry in state.get("history") or []:
        r_prev = int(entry.get("round", 0))
        for tid in entry.get("tasks") or []:
            if r_prev > last_used.get(tid, -(10**9)):
                last_used[tid] = r_prev

    chosen: list[str] = []
    chosen_set: set[str] = set()
    chosen_tiers: dict[str, str] = {}

    fallback_order = {
        "hard": ("hard", "medium", "easy"),
        "medium": ("medium", "easy", "hard"),
        "easy": ("easy", "medium", "hard"),
    }

    sp_ids_raw = state.get("spatial_ids")
    sp_sched = state.get("spatial_quota_schedule")
    sp_fixed = state.get("spatial_tier_quota")
    use_spatial = bool(sp_ids_raw) and (bool(sp_sched) or isinstance(sp_fixed, dict))

    if not use_spatial:
        for req_tier in TIERS:
            need = int(q.get(req_tier, 0))
            if need <= 0:
                continue
            picked_for_slot: list[str] = []
            for cand_tier in fallback_order[req_tier]:
                if len(picked_for_slot) >= need:
                    break
                pool = [
                    tid
                    for tid in all_ids
                    if state["tiers"][tid] == cand_tier and tid not in chosen_set
                ]
                pool.sort(key=lambda tid: (uses[tid], key(seed, "round", int(round_no), tid)))
                take = pool[: need - len(picked_for_slot)]
                for tid in take:
                    picked_for_slot.append(tid)
                    chosen.append(tid)
                    chosen_set.add(tid)
                    chosen_tiers[tid] = state["tiers"][tid]
                    uses[tid] += 1
    else:
        sp_set = set(sp_ids_raw) & set(all_ids)
        if sp_sched:
            sp_q = dict(sp_sched[(int(round_no) - 1) % len(sp_sched)])
        else:
            sp_q = dict(sp_fixed)
        cooldown = int(state.get("spatial_cooldown_rounds", 4))

        def _pick_from_tiers(cand_tiers, want_spatial: bool | None, count: int) -> int:
            picked = 0
            for cand_tier in cand_tiers:
                if picked >= count:
                    break
                pool = [
                    tid
                    for tid in all_ids
                    if state["tiers"][tid] == cand_tier
                    and tid not in chosen_set
                    and (want_spatial is None or ((tid in sp_set) == want_spatial))
                ]
                pool.sort(
                    key=lambda tid: (
                        uses[tid],
                        1 if (int(round_no) - last_used.get(tid, -(10**9)) < cooldown) else 0,
                        last_used.get(tid, -(10**9)),
                        key(seed, "round", int(round_no), tid),
                    )
                )
                for tid in pool[: count - picked]:
                    chosen.append(tid)
                    chosen_set.add(tid)
                    chosen_tiers[tid] = state["tiers"][tid]
                    uses[tid] += 1
                    picked += 1
            return picked

        for req_tier in TIERS:
            need = int(q.get(req_tier, 0))
            if need <= 0:
                continue
            need_sp = max(0, min(need, int(sp_q.get(req_tier, 0))))

            got_sp = _pick_from_tiers((req_tier,), True, need_sp)
            got_gn = _pick_from_tiers((req_tier,), False, need - got_sp)

            rem = need - got_sp - got_gn
            if rem > 0:
                rem -= _pick_from_tiers((req_tier,), None, rem)

            if rem > 0:
                _pick_from_tiers(fallback_order[req_tier][1:], None, rem)

    if len(chosen) != target_total or len(chosen_set) != target_total:
        raise ValueError(f"failed to draw {target_total} unique tasks for round {round_no}")

    state["uses"] = {tid: int(uses[tid]) for tid in all_ids}
    hist_entry = {
        "round": int(round_no),
        "tasks": list(chosen),
        "tiers": chosen_tiers,
    }
    if use_spatial:
        sp_set = set(sp_ids_raw) & set(all_ids)
        hist_entry["spatial_count"] = sum(1 for tid in chosen if tid in sp_set)
    state.setdefault("history", []).append(hist_entry)
    return chosen, state


def apply_demotions(
    tier_state: dict,
    round_no: int,
    parent_sha256: str,
    dev_baseline_runs: dict[str, list[dict]],
    *,
    thresholds: dict | None = None,
) -> tuple[dict, list[dict]]:
    """Move qualifying hard tasks into the easy tier after a round baseline.

    A task currently in 'hard' is demoted to 'easy' if its round baseline has at least ``min_runs``
    valid runs (default 2) and its mean scores satisfy TC >= 0.95, MF >= 0.70, AR >= 0.75.
    """
    state = copy.deepcopy(tier_state)
    th = {**DEMOTION_THRESHOLDS, **(thresholds or {})}
    min_runs = int(th["min_runs"])
    demoted: list[dict] = []

    for tid in sorted(dev_baseline_runs):
        if state["tiers"].get(tid) != "hard":
            continue
        runs = dev_baseline_runs[tid]
        means = {}
        ok = True
        for m in ("TC", "MF", "AR"):
            vals = [v for r in runs if (v := _metric_val(r, m)) is not None]
            if len(vals) < min_runs:
                ok = False
                break
            means[m] = float(sum(Decimal(str(x)) for x in vals) / Decimal(len(vals)))
            if means[m] < float(th[m]):
                ok = False
                break
        if ok:
            state["tiers"][tid] = "easy"
            ev = {
                "round": int(round_no),
                "task_id": tid,
                "parent_sha256": parent_sha256,
                "from": "hard",
                "to": "easy",
                "means": means,
                "n_runs": len(runs),
            }
            state.setdefault("demotions", []).append(ev)
            demoted.append(ev)

    return state, demoted
