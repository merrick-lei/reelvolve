"""Shared metric definitions, sampling and judge instructions."""

from decimal import Decimal
from pathlib import Path

PROMPTS = Path(__file__).with_name("prompts")

METRICS = ("TC", "MF", "AR", "VQ")
TC_SUBMETRICS = ("TC_items", "TC_cf")
TC_ITEMS_WEIGHT = Decimal("0.70")
TC_CF_WEIGHT = Decimal("0.30")
TC_CF_SLOTS = (
    "rigidity_and_scale",
    "solidity_and_occlusion",
    "permanence_and_continuity",
    "causality_and_mechanics",
    "world_geometry_and_optics",
)
TC_CF_LEVELS = (0, 1, 2)
TC_CF_SEVERITIES = frozenset({"minor", "major"})
TC_CF_BLEND_MEAN_WEIGHT = Decimal("0.70")
CONTROL_CATEGORIES = frozenset(
    {
        "action",
        "camera_motion",
        "framing",
        "interaction",
        "subject_binding",
        "event_order",
        "shot_structure",
        "state_change",
    }
)

FPS_SAMPLE = 2.0
MAX_FRAME_LONG_EDGE = 960
REF_LONG_EDGE = 768
JPEG_QUALITY = 90

SLOWDOWN_FACTOR = 3.0
SLOWDOWN_OUT_FPS = 3
SLOWDOWN_MAX_WIDTH = 800
SLOWDOWN_MAX_BYTES = 6_000_000

SLOWDOWN_NOTE_SINGLE = (
    "Sampling note: This video is uniformly slowed down 3x (1 second of original motion spans 3 seconds of video) "
    "so you can inspect foot contact, hand interaction, and camera continuity clearly. Interpret pacing at normal 1x "
    "speed and never penalize the artificial 3x slowdown as slow motion, lag, or freezing."
)
SLOWDOWN_NOTE_TC_CF = (
    "Sampling note: This video is uniformly slowed down 3x (1 second of original motion spans 3 seconds of video) "
    "so you can inspect collisions, rigid lengths, object permanence, and reflections clearly. Always interpret pacing "
    "and judge defect visibility at normal 1x viewing speed; never penalize the artificial 3x slowdown as slow motion, "
    "lag, or freezing. Anchor timestamps below refer to the original 1x timeline."
)

CORE_WEIGHT, STANDARD_WEIGHT = 3, 1
S_VALUE = {"met": 1.0, "partial": 0.5, "not_met": 0.0}
QUALITY_LEVELS = (0, 1, 2, 3, 4)


def prompt_text(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8")
