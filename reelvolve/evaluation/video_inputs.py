"""Prepare silent media and construct the four complementary judge requests."""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import judge, media


@dataclass(frozen=True)
class Video:
    path: Path
    sha256: str
    frames: int
    fps: float
    width: int
    height: int
    silent_source_sha256: str | None = None
    slowdown: float = 1.0
    out_fps: int | None = None

    def identity(self):
        out = {
            "type": "video",
            "sha256": self.sha256,
            "frames": self.frames,
            "fps": self.fps,
            "size": [self.width, self.height],
            "audio": False,
            "sampling": "provider_default"
            if self.slowdown == 1.0
            else f"slowdown_{self.slowdown:g}x",
            "silent_source_sha256": self.silent_source_sha256 or self.sha256,
        }
        if self.slowdown != 1.0:
            out["slowdown"] = self.slowdown
            out["out_fps"] = self.out_fps
        return out


def stream_hash(path):
    return subprocess.run(
        [
            media.ffmpeg(),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-f",
            "hash",
            "-hash",
            "sha256",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def silent_video(source, directory):
    source, directory = Path(source), Path(directory)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / (source_hash + ".mp4")
    proof = dest.with_suffix(".json")
    if dest.exists() or proof.exists():
        if not dest.is_file() or not proof.is_file():
            raise ValueError("incomplete silent video cache; inspect before recovery")
        record = json.loads(proof.read_text())
        if (
            record["source_sha256"] != source_hash
            or record["silent_sha256"] != hashlib.sha256(dest.read_bytes()).hexdigest()
        ):
            raise ValueError("silent video cache changed")
    else:
        temp = directory / (uuid.uuid4().hex + ".tmp.mp4")
        try:
            subprocess.run(
                [
                    media.ffmpeg(),
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(source),
                    "-map",
                    "0:v:0",
                    "-c:v",
                    "copy",
                    "-an",
                    "-map_metadata",
                    "-1",
                    str(temp),
                ],
                check=True,
                capture_output=True,
            )
            original_info, info = media.probe(source), media.probe(temp)
            vh = stream_hash(source)
            if info != original_info or stream_hash(temp) != vh:
                raise ValueError("silent copy changed video stream or timing")
            probe = subprocess.run(
                [media.ffmpeg(), "-hide_banner", "-i", str(temp)],
                check=False,
                timeout=60,
                capture_output=True,
                text=True,
            )
            if "Audio:" in probe.stderr:
                raise ValueError("silent copy still contains audio")
            digest = hashlib.sha256(temp.read_bytes()).hexdigest()
            temp.replace(dest)
            proof.write_text(
                json.dumps(
                    {
                        "source_sha256": source_hash,
                        "silent_sha256": digest,
                        "video_stream_sha256": vh,
                        "frames": info.frames,
                        "fps": info.fps,
                        "width": info.width,
                        "height": info.height,
                    },
                    indent=2,
                )
            )
        finally:
            temp.unlink(missing_ok=True)
        record = json.loads(proof.read_text())
    return Video(
        dest,
        record["silent_sha256"],
        record["frames"],
        record["fps"],
        record["width"],
        record["height"],
    )


def prepare(
    task, rubric: dict, final_1x: Video, final_3x: Video, proxy_3x: Video | None = None
) -> dict:
    """Build the four  single-pass requests: A (1x), B_prime (3x), C_prime (3x), D (3x TC_cf)."""
    frames = [
        media.Frame(label, index, ts, None)
        for label, index, ts in media.sample_points(final_1x.frames, final_1x.fps)
    ]
    refs = [media.reference_image(path) for path in task.references]

    return requests_for(task.prompt, rubric, refs, final_1x, final_3x, proxy_3x, frames)


def requests_for(prompt, rubric, refs, final_1x, final_3x, proxy_3x, frames):
    sys_a, msg_a, ex_a = judge.build_checklist(prompt, rubric, refs, final_1x, frames)
    sys_b, msg_b, ex_b = judge.build_appearance_motion(prompt, rubric, refs, final_3x, proxy_3x)
    sys_c, msg_c, ex_c = judge.build_visual_quality(prompt, final_3x)
    sys_d, msg_d, ex_d = judge.build_physics(prompt, final_3x, frames, proxy_3x)
    return {
        "A": (sys_a, msg_a, ex_a, judge.validate_a),
        "B_prime": (sys_b, msg_b, ex_b, judge.validate_appearance_motion),
        "C_prime": (sys_c, msg_c, ex_c, judge.validate_visual_quality),
        "D": (sys_d, msg_d, ex_d, judge.validate_tc_cf),
    }
