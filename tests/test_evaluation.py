"""Offline checks of media packaging, judgment validation and score composition."""

from __future__ import annotations

import json

import pytest

from reelvolve.config import Config
from reelvolve.evaluation import encoding
from reelvolve.evaluation.aggregation import score_observations, summarize
from reelvolve.evaluation.config import TC_CF_SLOTS
from reelvolve.evaluation.evaluator import evaluate, score_bundle
from reelvolve.evaluation.judge import MF_SLOTS, VQ_SLOTS
from reelvolve.evaluation.media import sample_points
from reelvolve.evaluation.metrics import combine_tc
from reelvolve.models.llm.client import Client


def observations(has_proxy=False):
    attribution = False if has_proxy else None
    slot = {
        "level": 3,
        "from_proxy": attribution,
        "identity_drift": False,
        "observation": "Consistent appearance.",
    }
    return {
        "A": {
            "shots": [{"shot": 1, "from": "F01", "to": "F02"}],
            "items": [
                {"id": key, "judgment": "met", "observation": "Visible.", "evidence": ["F01"]}
                for key in ["c1", "c2", "s1", "s2"]
            ],
            "references": [
                {"index": 1, "appears": True, "same_entity": True, "features": [True, True]}
            ],
        },
        "B_prime": {
            "ar": {
                "foreground": [dict(slot, appears=True, name="Square", refs=[1], same_entity=True)],
                "background": slot,
                "summary": "Stable.",
            },
            "mf": {
                **{
                    name: {
                        "applicable": True,
                        "level": 3,
                        "from_proxy": attribution,
                        "observation": "Stable motion.",
                    }
                    for name in MF_SLOTS
                },
                "summary": "Consistent.",
            },
        },
        "C_prime": {
            **{name: {"level": 3, "observation": "Stable."} for name in VQ_SLOTS},
            "critical_unusable": False,
            "summary": "Clear.",
        },
        "D": {
            "slots": {
                name: {"level": 2, "from_proxy": attribution, "exempted": "", "violations": []}
                for name in TC_CF_SLOTS
            },
            "summary": "No visible violations.",
        },
    }


def test_score_composition(sample_example):
    rows = observations()
    scored = score_observations(sample_example.rubric, rows, ["F01", "F02"], False)
    assert scored["overall"] == pytest.approx(0.875)
    assert scored["metrics"]["TC"]["value"] == 1.0
    assert scored["guards"]["Ref_Pass"] == 1
    assert combine_tc(1, 0)["TC"]["value"] == 0.7
    rows["A"]["items"][0]["judgment"] = "not_met"
    reduced = score_observations(sample_example.rubric, rows, ["F01", "F02"], False)
    assert reduced["tc_submetrics"]["TC_items"]["value"] == pytest.approx(5 / 8)


def test_missing_judgment_is_not_a_failed_delivery():
    missing = summarize({}, {})
    assert not missing["complete"] and missing["overall"] is None
    undelivered = summarize({}, {}, delivered=False)
    assert undelivered["complete"] and undelivered["overall"] == 0
    assert undelivered["guards"]["undelivered"]


def test_physics_requires_evidence_and_correct_proxy_context(sample_example):
    rubric = sample_example.rubric
    rows = observations(True)
    rows["D"] = observations()["D"]
    with pytest.raises(ValueError, match="Invalid D"):
        score_observations(rubric, rows, ["F01", "F02"], True)
    rows = observations()
    rows["D"]["slots"][TC_CF_SLOTS[0]]["level"] = 0
    with pytest.raises(ValueError, match="Invalid D"):
        score_observations(rubric, rows, ["F01", "F02"], False)


def test_anchors_cover_first_and_last_frames():
    anchors = sample_points(120, 24)
    assert len(anchors) == 12
    assert anchors[0] == ("F01", 0, 0)
    assert anchors[-1] == ("F12", 119, 119 / 24)


def test_judge_inputs_and_cached_responses(tmp_path, monkeypatch, sample_example):
    import subprocess

    from reelvolve.inference.renderer import FFMPEG

    video = tmp_path / "input.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=blue:size=320x320:rate=24:duration=5",
            "-f",
            "lavfi",
            "-i",
            "anullsrc",
            "-shortest",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(video),
        ],
        check=True,
        timeout=30,
    )
    slow = encoding.prepare_slowdown_video(video, tmp_path / "media")
    assert slow.fps == 3 and 14 <= slow.frames / slow.fps <= 16
    cfg = Config().judge
    cfg.base_url = "https://example.org/v1"
    cfg.model = "video-judge"
    from reelvolve.evaluation.config import PROMPTS

    lookup = {
        (PROMPTS / (file + ".md")).read_text(): key
        for key, file in zip(
            ("A", "B_prime", "C_prime", "D"),
            ("checklist", "appearance_motion", "visual_quality", "physics"),
            strict=True,
        )
    }
    seen = {}

    def respond(self, payload):
        system, user = payload["messages"]
        key = lookup[system["content"]]
        assert self.key_env == "REELVOLVE_JUDGE_API_KEY"
        seen[key] = [part["type"] for part in user["content"]].count("video_url")
        return {"choices": [{"message": {"content": json.dumps(observations(True)[key])}}]}

    monkeypatch.setattr(Client, "_post", respond)
    result = evaluate(sample_example, video, video, cfg, tmp_path / "scores")
    assert seen == {"A": 1, "B_prime": 2, "C_prime": 1, "D": 2}
    assert result["complete"]
    seen.clear()
    assert evaluate(sample_example, video, video, cfg, tmp_path / "scores") == result
    assert not seen
    bundle = json.loads((tmp_path / "scores/responses.json").read_text())
    assert score_bundle(sample_example, bundle)["overall"] == result["overall"]
    with pytest.raises(ValueError, match="changed"):
        evaluate(sample_example, video, None, cfg, tmp_path / "scores")
