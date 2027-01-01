"""Compute checklist, physics, appearance, motion and visual quality scores."""

from __future__ import annotations

from decimal import Decimal

from .config import (
    CONTROL_CATEGORIES,
    CORE_WEIGHT,
    STANDARD_WEIGHT,
    TC_CF_BLEND_MEAN_WEIGHT,
    TC_CF_SLOTS,
    TC_CF_WEIGHT,
    TC_ITEMS_WEIGHT,
)
from .judge import MF_SLOTS, VQ_SLOTS, visual_items
from .rubric import APPEARANCE_ROLES

OK, MISSING, NA, UNDELIVERED = "ok", "missing", "n/a", "undelivered"
S_MAP = {"met": Decimal(1), "partial": Decimal("0.5"), "not_met": Decimal(0)}
MAX_TC_CF_LEVEL = Decimal(2)


def metric(value, status=OK) -> dict:
    return {"value": value, "status": status}


def score_tc_ref(rubric: dict, a_response: dict) -> dict:
    """Compute TC (8 control categories, core:std = 3:1; fallback all visual) and binary Ref_Pass."""
    by_id = {it["id"]: it for it in a_response.get("items", [])}
    num_ctrl, den_ctrl = Decimal(0), Decimal(0)
    num_all, den_all = Decimal(0), Decimal(0)
    n_vis, n_judged = 0, 0
    rows = []

    for it in visual_items(rubric):
        n_vis += 1
        ans = by_id.get(it["id"], {})
        j = ans.get("judgment")
        w = Decimal(str(CORE_WEIGHT if it["priority"] == "core" else STANDARD_WEIGHT))
        s = S_MAP.get(j)
        in_ctrl = it.get("category") in CONTROL_CATEGORIES
        if s is not None:
            n_judged += 1
            num_all += w * s
            den_all += w
            if in_ctrl:
                num_ctrl += w * s
                den_ctrl += w
        rows.append(
            {
                "id": it["id"],
                "priority": it["priority"],
                "category": it["category"],
                "in_control": in_ctrl,
                "text": it["text"],
                "scope": it["scope"],
                "judgment": j,
                "w": int(w),
                "s": float(s) if s is not None else None,
                "evidence": ans.get("evidence", []),
                "observation": ans.get("observation", ""),
            }
        )

    if den_ctrl > 0:
        tc_exact = num_ctrl / den_ctrl
        tc_val = metric(float(tc_exact))
        used_fallback = False
    elif den_all > 0:
        tc_exact = num_all / den_all
        tc_val = metric(float(tc_exact))
        used_fallback = True
    else:
        tc_exact = None
        tc_val = metric(None, MISSING)
        used_fallback = True

    ref_by_idx = {r["index"]: r for r in a_response.get("references", [])}
    must_refs = [
        r
        for r in rubric.get("references", [])
        if r.get("role") in APPEARANCE_ROLES and r.get("must_appear")
    ]
    ref_pass = 1
    ref_failures = []
    for r in must_refs:
        ans = ref_by_idx.get(r["index"], {})
        if not (ans.get("appears") is True and ans.get("same_entity") is True):
            ref_pass = 0
            ref_failures.append(
                {
                    "index": r["index"],
                    "role": r.get("role"),
                    "entity": r.get("entity"),
                    "appears": ans.get("appears"),
                    "same_entity": ans.get("same_entity"),
                }
            )
    return {
        "TC": tc_val,
        "TC_items": dict(tc_val),
        "TC_items_exact": str(tc_exact) if tc_exact is not None else None,
        "tc_fallback": used_fallback,
        "u": (1 - n_judged / n_vis) if n_vis else None,
        "Ref_Pass": ref_pass,
        "ref_failures": ref_failures,
        "items": rows,
    }


def score_tc_cf(
    parsed: dict,
    *,
    aggregation: str = "mean",
    blend_mean_weight: Decimal | str = TC_CF_BLEND_MEAN_WEIGHT,
) -> dict:
    """Compute exact Decimal TC_cf scores (mean, min, blend) and Proxy_CF_Share from validated Request D."""
    alpha = Decimal(str(blend_mean_weight))
    if not (Decimal(0) <= alpha <= Decimal(1)):
        raise ValueError(f"blend_mean_weight must be in [0, 1], got {blend_mean_weight!r}")
    if aggregation not in ("mean", "blend"):
        raise ValueError(f"unsupported aggregation: {aggregation!r}")

    slots_raw = parsed["slots"]
    slot_out: dict[str, dict] = {}
    num = Decimal(0)
    den = MAX_TC_CF_LEVEL * Decimal(len(TC_CF_SLOTS))
    min_norm = Decimal(1)
    loss_total = Decimal(0)
    loss_proxy = Decimal(0)
    has_proxy_flag = False
    n_major_total = 0
    n_minor_total = 0

    for sname in TC_CF_SLOTS:
        cell = slots_raw[sname]
        lvl = Decimal(str(cell["level"]))
        norm = lvl / MAX_TC_CF_LEVEL
        num += lvl
        min_norm = min(min_norm, norm)
        loss = MAX_TC_CF_LEVEL - lvl
        loss_total += loss
        fp = cell.get("from_proxy")
        if fp is not None:
            has_proxy_flag = True
        if fp is True:
            loss_proxy += loss
        viols = list(cell.get("violations") or [])
        n_major = sum(1 for v in viols if v.get("severity") == "major")
        n_minor = sum(1 for v in viols if v.get("severity") == "minor")
        n_major_total += n_major
        n_minor_total += n_minor
        slot_out[sname] = {
            "level": int(cell["level"]),
            "norm": float(norm),
            "from_proxy": fp,
            "exempted": cell.get("exempted", ""),
            "n_major": n_major,
            "n_minor": n_minor,
            "violations": viols,
        }

    mean_d = num / den
    blend_d = alpha * mean_d + (Decimal(1) - alpha) * min_norm
    primary_d = mean_d if aggregation == "mean" else blend_d
    proxy_cf_share = float(loss_proxy / loss_total) if (has_proxy_flag and loss_total > 0) else None

    return {
        "TC_cf": metric(float(primary_d)),
        "TC_cf_exact": str(primary_d),
        "TC_cf_aggregation": aggregation,
        "TC_cf_mean": float(mean_d),
        "TC_cf_mean_exact": str(mean_d),
        "TC_cf_min": float(min_norm),
        "TC_cf_blend": float(blend_d),
        "TC_cf_blend_exact": str(blend_d),
        "tc_cf_blend_mean_weight": str(alpha),
        "Proxy_CF_Share": proxy_cf_share,
        "tc_cf_counts": {"major": n_major_total, "minor": n_minor_total},
        "tc_cf_slots": slot_out,
        "tc_cf_summary": parsed.get("summary", ""),
    }


def combine_tc(
    tc_items: float | Decimal | str,
    tc_cf: float | Decimal | str,
    *,
    w_items: Decimal | str = TC_ITEMS_WEIGHT,
    w_cf: Decimal | str = TC_CF_WEIGHT,
) -> dict:
    """Compute exact Decimal composite TC = w_items * TC_items + w_cf * TC_cf."""
    wi = Decimal(str(w_items))
    wc = Decimal(str(w_cf))
    if wi < 0 or wc < 0 or (wi + wc) != Decimal(1):
        raise ValueError(f"w_items + w_cf must equal 1 with nonnegative weights, got ({wi}, {wc})")
    vi = Decimal(str(tc_items))
    vc = Decimal(str(tc_cf))
    for name, val in (("tc_items", vi), ("tc_cf", vc)):
        if not val.is_finite() or val < 0 or val > 1:
            raise ValueError(f"{name} must be in [0, 1], got {val!r}")
    tc_d = wi * vi + wc * vc
    return {
        "TC": metric(float(tc_d)),
        "TC_exact": str(tc_d),
        "TC_items": metric(float(vi)),
        "TC_items_exact": str(vi),
        "TC_cf": metric(float(vc)),
        "TC_cf_exact": str(vc),
        "tc_weights": {"TC_items": str(wi), "TC_cf": str(wc)},
    }


def score_b_prime(rubric: dict, parsed: dict) -> dict:
    """Compute AR (0..4 with identity_drift -1 and missing must_appear fg=0) and MF (3 slots 0..4)."""
    ar = parsed["ar"]
    fg_raw = ar.get("foreground", [])
    bg = ar["background"]

    must_fg_refs = {
        r["index"]
        for r in rubric.get("references", [])
        if r.get("role") in ("character", "prop") and r.get("must_appear")
    }

    fg_eff_levels: list[Decimal] = []
    fg_detail = []
    seen_must_refs: set[int] = set()
    ar_from_proxy_losses, ar_total_losses = Decimal(0), Decimal(0)
    drift_count = 0

    for e in fg_raw:
        refs = set(e.get("refs") or [])
        is_must = bool(e.get("must_appear")) or bool(refs & must_fg_refs)
        seen_must_refs |= refs & must_fg_refs
        appears = bool(e.get("appears"))
        same = e.get("same_entity")
        if not appears:
            if is_must:
                fg_eff_levels.append(Decimal(0))
                ar_total_losses += Decimal(4)
            fg_detail.append(
                {
                    "name": e.get("name", ""),
                    "refs": sorted(refs),
                    "must_appear": is_must,
                    "appears": False,
                    "same_entity": same,
                    "level": 0 if is_must else None,
                    "effective_level": 0 if is_must else None,
                    "identity_drift": bool(e.get("identity_drift")),
                    "from_proxy": e.get("from_proxy"),
                    "placeholder_features": list(e.get("placeholder_features") or []),
                }
            )
            continue
        if is_must and same is False:
            l_eff = Decimal(0)
        else:
            d = Decimal(1) if e.get("identity_drift") else Decimal(0)
            if d > 0:
                drift_count += 1
            l_eff = max(Decimal(0), Decimal(str(e["level"])) - d)
        fg_eff_levels.append(l_eff)
        loss = Decimal(4) - l_eff
        ar_total_losses += loss
        if e.get("from_proxy") is True:
            ar_from_proxy_losses += loss
        fg_detail.append(
            {
                "name": e.get("name", ""),
                "refs": sorted(refs),
                "must_appear": is_must,
                "appears": True,
                "same_entity": same,
                "level": int(e["level"]),
                "effective_level": int(l_eff),
                "identity_drift": bool(e.get("identity_drift")),
                "from_proxy": e.get("from_proxy"),
                "placeholder_features": list(e.get("placeholder_features") or []),
            }
        )

    for omitted_ref in sorted(must_fg_refs - seen_must_refs):
        fg_eff_levels.append(Decimal(0))
        ar_total_losses += Decimal(4)
        fg_detail.append(
            {
                "name": f"omitted_ref_{omitted_ref}",
                "refs": [omitted_ref],
                "must_appear": True,
                "appears": False,
                "same_entity": False,
                "level": 0,
                "effective_level": 0,
                "identity_drift": False,
                "from_proxy": None,
                "placeholder_features": ["required foreground reference omitted by judge"],
            }
        )

    bg_d = Decimal(1) if bg.get("identity_drift") else Decimal(0)
    if bg_d > 0:
        drift_count += 1
    bg_eff = max(Decimal(0), Decimal(str(bg["level"])) - bg_d)
    ar_bg = bg_eff / Decimal(4)
    bg_loss = Decimal(4) - bg_eff
    ar_total_losses += bg_loss
    if bg.get("from_proxy") is True:
        ar_from_proxy_losses += bg_loss

    if fg_eff_levels:
        ar_fg = sum(fg_eff_levels) / (Decimal(4) * Decimal(len(fg_eff_levels)))
        ar_val = (ar_fg + ar_bg) / Decimal(2)
    else:
        ar_fg = None
        ar_val = ar_bg

    mf = parsed["mf"]
    mf_slots = {}
    num_mf, den_mf = Decimal(0), Decimal(0)
    mf_loss_total, mf_loss_proxy = Decimal(0), Decimal(0)
    for slot in MF_SLOTS:
        s = mf[slot]
        if s.get("applicable"):
            lvl = Decimal(str(s["level"]))
            num_mf += lvl
            den_mf += Decimal(4)
            loss = Decimal(4) - lvl
            mf_loss_total += loss
            if s.get("from_proxy") is True:
                mf_loss_proxy += loss
            mf_slots[slot] = {
                "applicable": True,
                "level": int(s["level"]),
                "from_proxy": s.get("from_proxy"),
                "observation": s.get("observation", ""),
            }
        else:
            mf_slots[slot] = {
                "applicable": False,
                "level": None,
                "from_proxy": None,
                "observation": s.get("observation", ""),
            }

    mf_val = metric(float(num_mf / den_mf)) if den_mf > 0 else metric(None, MISSING)
    proxy_motion_share = float(mf_loss_proxy / mf_loss_total) if mf_loss_total > 0 else None
    proxy_ar_share = float(ar_from_proxy_losses / ar_total_losses) if ar_total_losses > 0 else None

    return {
        "AR": metric(float(ar_val)),
        "AR_fg": float(ar_fg) if ar_fg is not None else None,
        "AR_bg": float(ar_bg),
        "ar_drift_count": drift_count,
        "proxy_ar_share": proxy_ar_share,
        "ar_detail": {
            "foreground": fg_detail,
            "background": {
                "refs": list(bg.get("refs") or []),
                "level": int(bg["level"]),
                "effective_level": int(bg_eff),
                "identity_drift": bool(bg.get("identity_drift")),
                "from_proxy": bg.get("from_proxy"),
                "placeholder_features": list(bg.get("placeholder_features") or []),
            },
            "summary": ar.get("summary", ""),
        },
        "MF": mf_val,
        "mf_slots": mf_slots,
        "mf_summary": mf.get("summary", ""),
        "Proxy_Motion_Share": proxy_motion_share,
    }


def score_c_prime(parsed: dict) -> dict:
    """Compute VQ 0 if critical_unusable else (clarity + temporal_stability + structural_integrity) / 12."""
    crit = bool(parsed["critical_unusable"])
    clr = Decimal(str(parsed["clarity"]["level"]))
    tmp = Decimal(str(parsed["temporal_stability"]["level"]))
    st = Decimal(str(parsed["structural_integrity"]["level"]))
    vq_val = Decimal(0) if crit else (clr + tmp + st) / Decimal(12)
    return {
        "VQ": metric(float(vq_val)),
        "critical_unusable": crit,
        "vq_slots": {
            slot: {
                "level": int(parsed[slot]["level"]),
                "observation": parsed[slot].get("observation", ""),
            }
            for slot in VQ_SLOTS
        },
        "vq_summary": parsed.get("summary", ""),
    }


def score_video(
    rubric: dict,
    a: dict | None,
    b_prime: dict | None,
    c_prime: dict | None,
    d: dict | None = None,
    *,
    delivered: bool = True,
) -> dict:
    """Assemble full  score record from validated A, B_prime, C_prime, and D (TC_cf) records."""
    tc_weights = {"TC_items": str(TC_ITEMS_WEIGHT), "TC_cf": str(TC_CF_WEIGHT)}
    if not delivered:
        zero = metric(0.0, UNDELIVERED)
        return {
            "TC": dict(zero),
            "TC_exact": "0",
            "TC_items": dict(zero),
            "TC_items_exact": "0",
            "TC_cf": dict(zero),
            "TC_cf_exact": "0",
            "tc_weights": tc_weights,
            "TC_cf_aggregation": "mean",
            "TC_cf_mean": 0.0,
            "TC_cf_mean_exact": "0",
            "TC_cf_min": 0.0,
            "TC_cf_blend": 0.0,
            "TC_cf_blend_exact": "0",
            "tc_cf_blend_mean_weight": str(TC_CF_BLEND_MEAN_WEIGHT),
            "Proxy_CF_Share": None,
            "tc_cf_counts": {"major": 0, "minor": 0},
            "tc_cf_slots": {},
            "tc_cf_summary": "",
            "MF": dict(zero),
            "AR": dict(zero),
            "VQ": dict(zero),
            "Ref_Pass": 0,
            "critical_unusable": False,
            "undelivered": True,
            "u": None,
            "tc_fallback": False,
            "items": [],
            "ref_failures": [],
            "AR_fg": None,
            "AR_bg": None,
            "ar_drift_count": 0,
            "proxy_ar_share": None,
            "ar_detail": {"foreground": [], "background": None, "summary": ""},
            "mf_slots": {},
            "mf_summary": "",
            "Proxy_Motion_Share": None,
            "vq_slots": {},
            "vq_summary": "",
        }

    out = {
        "TC": metric(None, MISSING),
        "TC_exact": None,
        "TC_items": metric(None, MISSING),
        "TC_items_exact": None,
        "TC_cf": metric(None, MISSING),
        "TC_cf_exact": None,
        "tc_weights": tc_weights,
        "TC_cf_aggregation": "mean",
        "TC_cf_mean": None,
        "TC_cf_mean_exact": None,
        "TC_cf_min": None,
        "TC_cf_blend": None,
        "TC_cf_blend_exact": None,
        "tc_cf_blend_mean_weight": str(TC_CF_BLEND_MEAN_WEIGHT),
        "Proxy_CF_Share": None,
        "tc_cf_counts": {"major": 0, "minor": 0},
        "tc_cf_slots": {},
        "tc_cf_summary": "",
        "MF": metric(None, MISSING),
        "AR": metric(None, MISSING),
        "VQ": metric(None, MISSING),
        "Ref_Pass": None,
        "critical_unusable": None,
        "undelivered": False,
        "u": None,
        "tc_fallback": False,
        "items": [],
        "ref_failures": [],
        "AR_fg": None,
        "AR_bg": None,
        "ar_drift_count": 0,
        "proxy_ar_share": None,
        "ar_detail": {"foreground": [], "background": None, "summary": ""},
        "mf_slots": {},
        "mf_summary": "",
        "Proxy_Motion_Share": None,
        "vq_slots": {},
        "vq_summary": "",
    }
    if a and a.get("valid"):
        out.update(score_tc_ref(rubric, a["response"]))

        out["TC"] = metric(None, MISSING)
        out["TC_exact"] = None
    if d and d.get("valid"):
        out.update(score_tc_cf(d["response"], aggregation="mean"))
    if out["TC_items"]["status"] == OK and out["TC_cf"]["status"] == OK:
        comb = combine_tc(out["TC_items_exact"], out["TC_cf_exact"])
        out["TC"] = comb["TC"]
        out["TC_exact"] = comb["TC_exact"]
        out["tc_weights"] = comb["tc_weights"]
    if b_prime and b_prime.get("valid"):
        out.update(score_b_prime(rubric, b_prime["response"]))
    if c_prime and c_prime.get("valid"):
        out.update(score_c_prime(c_prime["response"]))
    return out
