"""Build independent judge requests and validate structured observations."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import (
    CONTROL_CATEGORIES,
    QUALITY_LEVELS,
    SLOWDOWN_NOTE_SINGLE,
    SLOWDOWN_NOTE_TC_CF,
    TC_CF_LEVELS,
    TC_CF_SEVERITIES,
    TC_CF_SLOTS,
    prompt_text,
)
from .media import Frame, Image
from .rubric import APPEARANCE_ROLES

ROLE_NAMES = {
    "character": "character appearance",
    "prop": "prop appearance",
    "scene": "scene appearance",
    "style": "style reference",
    "layout": "spatial-layout reference",
    "camera": "camera/framing reference",
    "start_frame": "initial-state reference",
    "other": "other",
}
PRIORITY_NAMES = {"core": "core", "standard": "standard"}
CATEGORY_NAMES = {
    "subject_binding": "identity and position binding",
    "action": "action",
    "interaction": "contact and interaction",
    "state_change": "state change",
    "event_order": "event order",
    "framing": "framing and composition",
    "camera_motion": "camera motion",
    "shot_structure": "shot structure",
    "style": "style",
    "scene": "scene and environment",
    "text_watermark": "visible text and watermarks",
    "timing": "relative duration",
}
JUDGMENTS = {"met", "partial", "not_met", "unjudgeable"}
MF_SLOTS = ("kinematics", "physics_grounding", "camera_execution")
VQ_SLOTS = ("clarity", "temporal_stability", "structural_integrity")

ANCHOR_RE = re.compile(r"^F\d{2,3}$")
HAN_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class ExpectA:
    items: list[str]
    frames: list[str]
    rf_refs: dict[int, int] = field(default_factory=dict)
    appearance: set[int] = field(default_factory=set)
    judgments: set[str] = field(default_factory=lambda: set(JUDGMENTS))


@dataclass
class ExpectBPrime:
    has_proxy: bool
    must_appear_fg_refs: set[int] = field(default_factory=set)


@dataclass
class ExpectCPrime:
    pass


@dataclass(frozen=True)
class ExpectD:
    frames: tuple[str, ...]
    has_proxy: bool


def visual_items(rubric: dict) -> list[dict]:
    return [it for it in rubric["items"] if it["priority"] in ("core", "standard")]


def _item_lines(items: list[dict]) -> str:
    return "\n".join(
        f"- {it['id']} | {PRIORITY_NAMES[it['priority']]} | {CATEGORY_NAMES.get(it['category'], it['category'])}"
        f" | {it['scope']} | {it['text']}"
        for it in items
    )


def _format_ref_manifest(rubric: dict, *, only_appearance: bool = False) -> str:
    lines = []
    for r in rubric.get("references", []):
        role = r.get("role")
        if only_appearance and role not in (*APPEARANCE_ROLES, "style"):
            continue
        feats = "; ".join(r.get("key_features") or [])
        lines.append(
            f"- Image {r['index']} (role={role}, must_appear={r.get('must_appear')}, entity={r.get('entity')}): {feats}"
        )
    return "\n".join(lines) if lines else "(No appearance reference images)"


def _format_ctrl_checklist(rubric: dict) -> str:
    lines = []
    for it in rubric.get("items", []):
        if not it.get("visual", True):
            continue
        if it.get("category") in CONTROL_CATEGORIES:
            lines.append(
                f"- [{it['id']} | {it['priority']} | {it['category']} | {it.get('scope', '')}] {it['text']}"
            )
    if not lines:
        for it in rubric.get("items", []):
            if it.get("visual", True):
                lines.append(
                    f"- [{it['id']} | {it['priority']} | {it.get('category', '')}] {it['text']}"
                )
    return "\n".join(lines)


def build_checklist(
    prompt: str, rubric: dict, ref_images: list[Image], final_video, frames: list[Frame]
):
    """Request A: 1x complete silent final MP4 with timestamp anchors for checklist & Ref_Pass."""
    items = visual_items(rubric)
    content: list = [
        f"## Original prompt\n{prompt}\n\n## Checklist ({len(items)} items)\n{_item_lines(items)}"
    ]
    expect = ExpectA(items=[it["id"] for it in items], frames=[f.label for f in frames])
    refs = []
    for ref, img in zip(rubric["references"], ref_images):
        role = ref["role"]
        if role in APPEARANCE_ROLES:
            feats = ref["key_features"]
            note = (
                f"Image {ref['index']} ({ROLE_NAMES[role]}: {ref['entity']}): answer appears, same_entity and features. "
                f"Key features: " + "; ".join(f"{k}. {x}" for k, x in enumerate(feats, 1))
            )
            expect.rf_refs[ref["index"]] = len(feats)
            expect.appearance.add(ref["index"])
        elif role == "style":
            feats = ref["key_features"]
            note = (
                f"Image {ref['index']} ({ROLE_NAMES[role]}): answer features. "
                f"Style features: " + "; ".join(f"{k}. {x}" for k, x in enumerate(feats, 1))
            )
            expect.rf_refs[ref["index"]] = len(feats)
        else:
            note = f"Image {ref['index']} ({ROLE_NAMES.get(role, role)}: {ref['entity']}): evidence only; no reference answer required."
        refs += [note, img]
    if refs:
        content.append("## Reference images")
        content += refs
    content += [
        "## Complete silent final video (1x original speed)",
        final_video,
        "Final-video evidence time anchors:",
        *[f"{f.label} · {f.time:.2f} s" for f in frames],
        "Complete all three assessment steps and return JSON only, with all observations in English.",
    ]
    return prompt_text("checklist.md"), [{"role": "user", "content": content}], expect


def build_appearance_motion(
    prompt: str, rubric: dict, ref_images: list[Image], final_3x, proxy_3x=None
):
    """Request B': 3x slowed final MP4 (+ optional 3x proxy) for AR 0..4 and MF 0..4."""
    has_proxy = proxy_3x is not None
    must_fg = {
        r["index"]
        for r in rubric.get("references", [])
        if r.get("role") in ("character", "prop") and r.get("must_appear")
    }
    app_idxs = {
        r["index"]
        for r in rubric.get("references", [])
        if r.get("role") in (*APPEARANCE_ROLES, "style")
    }
    slow_prefix = (
        (SLOWDOWN_NOTE_SINGLE + "\n\n") if getattr(final_3x, "slowdown", 1.0) != 1.0 else ""
    )
    content: list = [
        (
            f"{slow_prefix}## Original prompt\n{prompt}\n\n"
            f"## Appearance and style reference manifest\n{_format_ref_manifest(rubric, only_appearance=True)}"
        )
    ]
    for ref, img in zip(rubric.get("references", []), ref_images):
        if ref["index"] in app_idxs:
            content += [f"Reference Image {ref['index']}:", img]
    content += ["## Video 1: Complete silent final video", final_3x]
    if has_proxy:
        content += [
            "## Video 2: 3D proxy video (for from_proxy attribution only; never score the proxy)",
            proxy_3x,
        ]
    else:
        content.append(
            "## No proxy video used\nNo proxy was supplied to the video model; set every from_proxy field to null."
        )
    content.append(
        "Evaluate AR and MF strictly according to the rubric and return JSON only, with all free-text fields in English."
    )
    expect = ExpectBPrime(has_proxy=has_proxy, must_appear_fg_refs=must_fg)
    return prompt_text("appearance_motion.md"), [{"role": "user", "content": content}], expect


def build_visual_quality(prompt: str, final_3x):
    """Request C': 3x slowed final MP4 for VQ 0..4 and critical_unusable fuse."""
    slow_prefix = (
        (SLOWDOWN_NOTE_SINGLE + "\n\n") if getattr(final_3x, "slowdown", 1.0) != 1.0 else ""
    )
    content: list = [
        f"{slow_prefix}## Original prompt (ONLY for exempting intended styles, visual effects, flicker, freeze frames, or cuts; never judge task compliance)\n{prompt}",
        "## Complete silent final video",
        final_3x,
        "Evaluate underlying visual stability (VQ) and return JSON only, with all observations in English.",
    ]
    return prompt_text("visual_quality.md"), [{"role": "user", "content": content}], ExpectCPrime()


def build_physics(prompt: str, final_3x, frames: list[Frame], proxy_3x=None):
    """Request D (TC_cf): 3x slowed final MP4 (+ optional 3x proxy) with 1x evidence anchors for 5 fixed 0/1/2 slots."""
    has_proxy = proxy_3x is not None
    labels = tuple(f.label for f in frames)
    content: list = [
        f"## Original prompt\n{prompt}\n\n{SLOWDOWN_NOTE_TC_CF}",
        "## Video 1: Complete silent final video (3x slowed for inspection)",
        final_3x,
        "Original 1x evidence time anchors:",
        *[f"{f.label} · {float(f.time):.2f} s" for f in frames],
    ]
    if has_proxy:
        content += [
            "## Video 2: 3D proxy video (3x slowed, for from_proxy attribution ONLY — never score the proxy)",
            proxy_3x,
        ]
    else:
        content.append("## Video 2: None provided (set every from_proxy field strictly to null).")
    content.append(
        "Audit all five fixed physical/counterfactual slots strictly following the scope boundaries and "
        "evidence-bound 0/1/2 rules. Return JSON only, with all free-text fields in English."
    )
    return (
        prompt_text("physics.md"),
        [{"role": "user", "content": content}],
        ExpectD(frames=labels, has_proxy=has_proxy),
    )


def _is_valid_int_in(val, allowed) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val in allowed


def _labels_ok(labels, known, where, errors):
    if not isinstance(labels, list) or any(x not in known for x in labels):
        errors.append(f"{where}: frame labels must be a list of {known[0]}..{known[-1]}")


def validate_a(obj: dict, ex: ExpectA) -> list[str]:
    if not isinstance(obj, dict):
        return ["root must be a JSON object"]
    errors: list[str] = []
    known = ex.frames
    shots = obj.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("shots: needs a nonempty list")
    else:
        for s in shots:
            if not isinstance(s, dict) or s.get("from") not in known or s.get("to") not in known:
                errors.append(
                    f"shots: shot {s.get('shot') if isinstance(s, dict) else '?'} needs valid from/to labels"
                )
    items = obj.get("items")
    got = {}
    if not isinstance(items, list):
        errors.append("items: needs a list")
        items = []
    for it in items:
        if not isinstance(it, dict) or it.get("id") not in ex.items:
            errors.append(
                f"items: unexpected entry {it.get('id') if isinstance(it, dict) else it!r}"
            )
            continue
        if it["id"] in got:
            errors.append(f"items: {it['id']} judged twice")
        got[it["id"]] = it
        if it.get("judgment") not in ex.judgments:
            errors.append(f"items: {it['id']} judgment must be one of {sorted(ex.judgments)}")
        _labels_ok(it.get("evidence"), known, f"items: {it['id']} evidence", errors)
        if not isinstance(it.get("observation"), str):
            errors.append(f"items: {it['id']} needs an observation string")
    missing = [i for i in ex.items if i not in got]
    if missing:
        errors.append(f"items: missing judgments for {missing}")
    if ex.rf_refs:
        refs = obj.get("references")
        seen = {}
        if not isinstance(refs, list):
            errors.append("references: needs a list")
            refs = []
        for r in refs:
            idx = r.get("index") if isinstance(r, dict) else None
            if idx not in ex.rf_refs:
                errors.append(f"references: unexpected entry {idx!r}")
                continue
            seen[idx] = r
            n = ex.rf_refs[idx]
            if idx in ex.appearance:
                if not isinstance(r.get("appears"), bool):
                    errors.append(f"references: Image {idx} appears must be true/false")
                elif r["appears"]:
                    if not isinstance(r.get("same_entity"), bool):
                        errors.append(f"references: Image {idx} same_entity must be true/false")
                    f = r.get("features")
                    if not (
                        isinstance(f, list) and len(f) == n and all(isinstance(x, bool) for x in f)
                    ):
                        errors.append(
                            f"references: Image {idx} features must be {n} true/false values"
                        )
            else:
                f = r.get("features")
                if not (
                    isinstance(f, list) and len(f) == n and all(isinstance(x, bool) for x in f)
                ):
                    errors.append(f"references: Image {idx} features must be {n} true/false values")
        absent = [i for i in ex.rf_refs if i not in seen]
        if absent:
            errors.append(f"references: missing answers for Image {absent}")
    return errors


def validate_appearance_motion(obj: dict, ex: ExpectBPrime) -> list[str]:
    if not isinstance(obj, dict):
        return ["root must be a JSON object"]
    errs: list[str] = []
    ar = obj.get("ar")
    mf = obj.get("mf")
    if not isinstance(ar, dict) or not isinstance(mf, dict):
        return ["missing ar or mf object"]
    fg = ar.get("foreground")
    bg = ar.get("background")
    if not isinstance(fg, list) or not isinstance(bg, dict):
        errs.append("invalid ar.foreground or ar.background")
    else:
        seen_refs: set[int] = set()
        for idx, e in enumerate(fg):
            if not isinstance(e, dict):
                errs.append(f"ar.foreground[{idx}] must be an object")
                continue
            if not isinstance(e.get("appears"), bool):
                errs.append(f"ar.foreground[{idx}].appears must be boolean")
            if not _is_valid_int_in(e.get("level"), QUALITY_LEVELS):
                errs.append(
                    f"ar.foreground[{idx}].level must be integer 0..4, got {e.get('level')!r}"
                )
            if not isinstance(e.get("identity_drift"), bool):
                errs.append(f"ar.foreground[{idx}].identity_drift must be boolean")
            fp = e.get("from_proxy")
            if ex.has_proxy and not isinstance(fp, bool):
                errs.append(f"ar.foreground[{idx}].from_proxy must be boolean when proxy provided")
            if not ex.has_proxy and fp is not None:
                errs.append(f"ar.foreground[{idx}].from_proxy must be null without proxy")
            feats = e.get("placeholder_features")
            if feats is not None and not (
                isinstance(feats, list) and all(isinstance(x, str) for x in feats)
            ):
                errs.append(f"ar.foreground[{idx}].placeholder_features must be a list of strings")
            for r in e.get("refs") or []:
                if isinstance(r, int) and not isinstance(r, bool):
                    seen_refs.add(r)
        missing_refs = sorted(ex.must_appear_fg_refs - seen_refs)
        if missing_refs:
            errs.append(f"ar.foreground missing must_appear refs: {missing_refs}")
        if not _is_valid_int_in(bg.get("level"), QUALITY_LEVELS):
            errs.append(f"ar.background.level must be integer 0..4, got {bg.get('level')!r}")
        if not isinstance(bg.get("identity_drift"), bool):
            errs.append("ar.background.identity_drift must be boolean")
        bfp = bg.get("from_proxy")
        if ex.has_proxy and not isinstance(bfp, bool):
            errs.append("ar.background.from_proxy must be boolean when proxy provided")
        if not ex.has_proxy and bfp is not None:
            errs.append("ar.background.from_proxy must be null without proxy")
        bfeats = bg.get("placeholder_features")
        if bfeats is not None and not (
            isinstance(bfeats, list) and all(isinstance(x, str) for x in bfeats)
        ):
            errs.append("ar.background.placeholder_features must be a list of strings")
    if not isinstance(ar.get("summary"), str):
        errs.append("ar.summary must be a string")

    for slot in MF_SLOTS:
        s = mf.get(slot)
        if not isinstance(s, dict):
            errs.append(f"mf.{slot} missing")
            continue
        app = s.get("applicable")
        if not isinstance(app, bool):
            errs.append(f"mf.{slot}.applicable must be boolean")
            continue
        if slot != "kinematics" and not app:
            errs.append(f"mf.{slot}.applicable must be true")
        if app:
            if not _is_valid_int_in(s.get("level"), QUALITY_LEVELS):
                errs.append(f"mf.{slot}.level must be integer 0..4, got {s.get('level')!r}")
            fp = s.get("from_proxy")
            if ex.has_proxy and not isinstance(fp, bool):
                errs.append(f"mf.{slot}.from_proxy must be boolean when proxy provided")
            if not ex.has_proxy and fp is not None:
                errs.append(f"mf.{slot}.from_proxy must be null without proxy")
        else:
            if s.get("level") is not None:
                errs.append(f"mf.{slot}.level must be null when applicable is false")
        if not isinstance(s.get("observation"), str):
            errs.append(f"mf.{slot}.observation must be a string")
    if not isinstance(mf.get("summary"), str):
        errs.append("mf.summary must be a string")
    return errs


def validate_visual_quality(obj: dict, ex: ExpectCPrime) -> list[str]:
    if not isinstance(obj, dict):
        return ["root must be a JSON object"]
    errs: list[str] = []
    if not isinstance(obj.get("critical_unusable"), bool):
        errs.append("critical_unusable must be boolean")
    for slot in VQ_SLOTS:
        s = obj.get(slot)
        if not isinstance(s, dict):
            errs.append(f"{slot} missing")
            continue
        if not _is_valid_int_in(s.get("level"), QUALITY_LEVELS):
            errs.append(f"{slot}.level must be integer 0..4, got {s.get('level')!r}")
        if not isinstance(s.get("observation"), str):
            errs.append(f"{slot}.observation must be a string")
    if not isinstance(obj.get("summary"), str):
        errs.append("summary must be a string")
    return errs


def validate_tc_cf(parsed: dict, expect: ExpectD, *, forbid_han: bool = True) -> list[str]:
    """Strictly validate a parsed JSON response for Request D (TC_cf) with hard 0/1/2 bijection and 0-Han check."""
    errs: list[str] = []
    if not isinstance(parsed, dict):
        return ["top-level response must be a JSON object"]

    expected_top = {"slots", "summary"}
    missing_top = expected_top - set(parsed)
    extra_top = set(parsed) - expected_top
    if missing_top:
        errs.append(f"missing top-level key(s): {sorted(missing_top)}")
    if extra_top:
        errs.append(f"unexpected top-level key(s): {sorted(extra_top)}")

    summary = parsed.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errs.append("summary must be a non-empty string")
    elif forbid_han and HAN_RE.search(summary):
        errs.append("summary must be written in English (found Chinese characters)")

    slots = parsed.get("slots")
    if not isinstance(slots, dict):
        errs.append("slots must be a JSON object")
        return errs

    exp_slots = set(TC_CF_SLOTS)
    if set(slots) != exp_slots:
        miss = sorted(exp_slots - set(slots))
        ext = sorted(set(slots) - exp_slots)
        if miss:
            errs.append(f"missing slot(s): {miss}")
        if ext:
            errs.append(f"unexpected slot(s): {ext}")

    valid_frames = set(expect.frames)
    req_slot_keys = {"level", "from_proxy", "exempted", "violations"}

    for sname in TC_CF_SLOTS:
        if sname not in slots:
            continue
        cell = slots[sname]
        if not isinstance(cell, dict):
            errs.append(f"slots.{sname} must be an object")
            continue
        miss_k = sorted(req_slot_keys - set(cell))
        ext_k = sorted(set(cell) - req_slot_keys)
        if miss_k:
            errs.append(f"slots.{sname} missing key(s): {miss_k}")
        if ext_k:
            errs.append(f"slots.{sname} unexpected key(s): {ext_k}")

        lvl = cell.get("level")
        lvl_ok = _is_valid_int_in(lvl, TC_CF_LEVELS)
        if not lvl_ok:
            errs.append(f"slots.{sname}.level must be integer 0, 1, or 2 (got {lvl!r})")

        fp = cell.get("from_proxy")
        if not expect.has_proxy:
            if fp is not None:
                errs.append(
                    f"slots.{sname}.from_proxy must be null when no proxy is supplied (got {fp!r})"
                )
        else:
            if not isinstance(fp, bool):
                errs.append(
                    f"slots.{sname}.from_proxy must be boolean when proxy is supplied (got {fp!r})"
                )
            elif lvl_ok and lvl == 2 and fp is not False:
                errs.append(f"slots.{sname}.from_proxy must be false when level == 2")

        ex = cell.get("exempted")
        if not isinstance(ex, str):
            errs.append(f'slots.{sname}.exempted must be a string (use "" if none)')
        elif forbid_han and HAN_RE.search(ex):
            errs.append(f"slots.{sname}.exempted must be in English (found Chinese characters)")

        viols = cell.get("violations")
        if not isinstance(viols, list):
            errs.append(f"slots.{sname}.violations must be a list")
            continue

        n_major = 0
        n_minor = 0
        for idx, v in enumerate(viols):
            vp = f"slots.{sname}.violations[{idx}]"
            if not isinstance(v, dict):
                errs.append(f"{vp} must be an object")
                continue
            vkeys = {"severity", "anchors", "detail"}
            if set(v) != vkeys:
                errs.append(f"{vp} must have exact keys {sorted(vkeys)}, got {sorted(v)}")
            sev = v.get("severity")
            if sev not in TC_CF_SEVERITIES:
                errs.append(f'{vp}.severity must be "minor" or "major" (got {sev!r})')
            elif sev == "major":
                n_major += 1
            else:
                n_minor += 1

            anchors = v.get("anchors")
            if not isinstance(anchors, list) or not anchors:
                errs.append(f"{vp}.anchors must be a non-empty list of anchor labels")
            else:
                for a in anchors:
                    if (
                        not isinstance(a, str)
                        or (valid_frames and a not in valid_frames)
                        or (not valid_frames and not ANCHOR_RE.match(a))
                    ):
                        errs.append(f"{vp}.anchors contains invalid anchor {a!r}")

            detail = v.get("detail")
            if not isinstance(detail, str) or not detail.strip():
                errs.append(f"{vp}.detail must be a non-empty string")
            elif forbid_han and HAN_RE.search(detail):
                errs.append(f"{vp}.detail must be in English (found Chinese characters)")

        if lvl_ok:
            if lvl == 2 and viols:
                errs.append(
                    f"slots.{sname}: level == 2 requires empty violations [] (got {len(viols)})"
                )
            elif lvl == 1 and (len(viols) == 0 or n_major > 0):
                errs.append(
                    f"slots.{sname}: level == 1 requires >=1 minor and 0 major violations "
                    f"(got minor={n_minor}, major={n_major})"
                )
            elif lvl == 0 and n_major == 0:
                errs.append(
                    f"slots.{sname}: level == 0 requires >=1 major violation "
                    f"(got minor={n_minor}, major={n_major})"
                )

    return errs
