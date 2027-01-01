"""Validate task rubrics and their grounding in the original prompt."""

from __future__ import annotations

import re
import unicodedata

APPEARANCE_ROLES = ("character", "prop", "scene")
RF_ROLES = APPEARANCE_ROLES + ("style",)  # roles scored by reference fidelity (RF)
ROLES = RF_ROLES + ("layout", "camera", "start_frame", "other")
CATEGORIES = {
    key: key.replace("_", " ")
    for key in (
        "subject_binding",
        "action",
        "interaction",
        "state_change",
        "event_order",
        "framing",
        "camera_motion",
        "shot_structure",
        "style",
        "scene",
        "text_watermark",
        "timing",
        "audio",
    )
}
PRIORITY_BY_PREFIX = {"c": "core", "s": "standard", "a": "none"}
TOP_KEYS = {"task_id", "summary", "shot_plan", "references", "items", "notes"}
SHOT_KEYS = {"shot", "label", "approx_start_s", "approx_end_s"}
REF_KEYS = {"index", "role", "entity", "key_features", "must_appear", "source_spans", "note"}
ITEM_KEYS = {
    "id",
    "priority",
    "category",
    "text",
    "scope",
    "visual",
    "source_spans",
}  # every visual item goes to the judge
VISUAL_ITEMS, CORE_ITEMS, MAX_AUDIO_ITEMS = (4, 16), (2, 5), 8

MAX_QUOTE, MAX_TEXT, MAX_SCOPE = 160, 240, 40
MAX_SUMMARY, MAX_LABEL, MAX_ENTITY, MAX_FEATURE, MAX_NOTE = 320, 80, 80, 60, 400

QUOTE_FOLD = str.maketrans({c: '"' for c in "“”„‟「」『』"} | {c: "'" for c in "‘’‚‛"})


def normalize(text: str) -> str:
    """Comparison form for quotes: NFKC (full-width punctuation folded), quote marks folded, no whitespace."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).translate(QUOTE_FOLD))


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(rubric, task: dict, forbidden_terms=()) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(rubric, dict):
        return ["top level is not a JSON object"], warnings
    prompt = normalize(task["prompt"])
    duration = task["duration_sec"]

    def keys(obj, allowed, where):
        if not isinstance(obj, dict):
            errors.append(f"{where}: not an object")
            return False
        missing, extra = allowed - obj.keys(), obj.keys() - allowed
        if missing:
            errors.append(f"{where}: missing {sorted(missing)}")
        if extra:
            errors.append(f"{where}: unknown fields {sorted(extra)}")
        return not missing

    def text_field(value, where, limit, allow_empty=False):
        if not isinstance(value, str) or (not value.strip() and not allow_empty):
            errors.append(f"{where}: needs a nonempty string")
        elif len(value) > limit:
            errors.append(f"{where}: longer than {limit} characters")

    def quotes(value, where, low, high, lenient=False):

        if not isinstance(value, list) or not low <= len(value) <= high:
            errors.append(f"{where}.source_spans: needs {low}-{high} quotes")
            return
        for quote in value:
            if not isinstance(quote, str) or not quote.strip():
                errors.append(f"{where}.source_spans: empty quote")
                continue
            n = normalize(quote)
            if len(n) > MAX_QUOTE:
                errors.append(
                    f"{where}.source_spans: quote longer than {MAX_QUOTE} characters: {quote[:30]}…"
                )
            elif n not in prompt:
                (warnings if lenient else errors).append(
                    f"{where}.source_spans: not found verbatim in the prompt: 「{quote[:40]}」"
                )

    def leaked(text, where):
        hits = sorted({t for t in forbidden_terms if t in text})
        if hits:
            warnings.append(f"{where}: uses restricted wording {hits}")

    keys(rubric, TOP_KEYS, "rubric")
    if rubric.get("task_id") != task["id"]:
        errors.append(f"task_id must be {task['id']}")
    text_field(rubric.get("summary"), "summary", MAX_SUMMARY)

    plan = rubric.get("shot_plan")
    if not isinstance(plan, list):
        errors.append("shot_plan: needs a list (empty when the prompt has no explicit shots)")
        plan = []
    last_end = 0.0
    for i, shot in enumerate(plan, 1):
        where = f"shot_plan[{i}]"
        if not keys(shot, SHOT_KEYS, where):
            continue
        if shot["shot"] != i:
            errors.append(f"{where}: shots must be numbered 1..k in order")
        text_field(shot["label"], f"{where}.label", MAX_LABEL)
        a, b = shot["approx_start_s"], shot["approx_end_s"]
        if a is None and b is None:
            continue
        if not (_is_num(a) and _is_num(b)) or not 0 <= a < b:
            errors.append(
                f"{where}: approx_start_s/approx_end_s must both be null or numbers with start < end"
            )
        elif a < last_end - 0.05:
            errors.append(f"{where}: shot times overlap the previous shot")
        else:
            last_end = b
    if last_end > duration + 0.5:
        warnings.append(f"shot_plan runs to {last_end:g} s but the video is {duration} s")

    refs = rubric.get("references")
    n_refs = len(task["references"])
    if not isinstance(refs, list) or len(refs) != n_refs:
        errors.append(f"references: must list all {n_refs} images in order")
        refs = []
    for i, ref in enumerate(refs, 1):
        where = f"Image {i}"
        if not keys(ref, REF_KEYS, where):
            continue
        if ref["index"] != i:
            errors.append(f"{where}: index must be {i}")
        role = ref["role"]
        if role not in ROLES:
            errors.append(f"{where}: role must be one of {list(ROLES)}")
        text_field(ref["entity"], f"{where}.entity", MAX_ENTITY)
        feats = ref["key_features"]
        low, high = (2, 5) if role in APPEARANCE_ROLES else (1, 3) if role == "style" else (0, 0)
        if not isinstance(feats, list) or not low <= len(feats) <= high:
            errors.append(f"{where}.key_features: role {role} needs {low}-{high} features")
        else:
            for f in feats:
                text_field(f, f"{where}.key_features", MAX_FEATURE)
                if isinstance(f, str):
                    leaked(f, where)
        if not isinstance(ref["must_appear"], bool):
            errors.append(f"{where}.must_appear: needs true/false")
        elif ref["must_appear"] and role not in APPEARANCE_ROLES:
            errors.append(
                f"{where}.must_appear: only character/prop/scene references can be required to appear"
            )
        quotes(ref["source_spans"], where, 0, 3)
        text_field(ref["note"], f"{where}.note", MAX_NOTE, allow_empty=True)
        if isinstance(ref["entity"], str):
            leaked(ref["entity"], where)

    items = rubric.get("items")
    if not isinstance(items, list):
        errors.append("items: needs a list")
        items = []
    seen, counts = set(), {"core": 0, "standard": 0, "none": 0}
    categories = set()
    for it in items:
        where = f"item {it.get('id', '?')}" if isinstance(it, dict) else "item"
        if not keys(it, ITEM_KEYS, where):
            continue
        iid = it["id"]
        if not isinstance(iid, str) or not re.fullmatch(r"[csa][1-9][0-9]*", iid):
            errors.append(f"{where}: id must look like c1 / s1 / a1")
            continue
        if iid in seen:
            errors.append(f"{where}: duplicate id")
        seen.add(iid)
        expected_priority = PRIORITY_BY_PREFIX[iid[0]]
        if it["priority"] != expected_priority:
            errors.append(
                f"{where}: priority must be {expected_priority} for an id starting with {iid[0]}"
            )
        else:
            counts[expected_priority] += 1
        cat = it["category"]
        if cat not in CATEGORIES:
            errors.append(f"{where}: category must be one of {list(CATEGORIES)}")
        categories.add(cat)
        text_field(it["text"], f"{where}.text", MAX_TEXT)
        text_field(it["scope"], f"{where}.scope", MAX_SCOPE)
        quotes(
            it["source_spans"], where, 1, 3, lenient=isinstance(iid, str) and iid.startswith("a")
        )
        if isinstance(it["text"], str):
            leaked(it["text"], where)
        audio = iid[0] == "a"
        if audio:
            if cat != "audio" or it["visual"] is not False:
                errors.append(f"{where}: audio items need category audio and visual false")
            continue
        if cat == "audio" or it["visual"] is not True:
            errors.append(f"{where}: c/s items are visual (visual true, category not audio)")

    visual = counts["core"] + counts["standard"]
    if not VISUAL_ITEMS[0] <= visual <= VISUAL_ITEMS[1]:
        errors.append(f"items: {visual} visual items, needs {VISUAL_ITEMS[0]}-{VISUAL_ITEMS[1]}")
    if not CORE_ITEMS[0] <= counts["core"] <= CORE_ITEMS[1]:
        errors.append(f"items: {counts['core']} core items, needs {CORE_ITEMS[0]}-{CORE_ITEMS[1]}")
    if counts["none"] > MAX_AUDIO_ITEMS:
        errors.append(f"items: {counts['none']} audio items, at most {MAX_AUDIO_ITEMS}")
    if len(plan) > 1 and "shot_structure" not in categories:
        warnings.append("the prompt has several shots but no shot_structure item")

    notes = rubric.get("notes")
    if not isinstance(notes, list) or len(notes) > 6:
        errors.append("notes: needs a list of at most 6 strings")
    else:
        for note in notes:
            text_field(note, "notes", 300)
    return errors, warnings
