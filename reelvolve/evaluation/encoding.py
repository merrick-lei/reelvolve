"""Encode videos for inline transport with timing and visual fidelity checks."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from . import config, media
from . import video_inputs as VI
from .media import Image

STRING_LIMIT = 20_000_000
JPEG_PREFIX = "data:image/jpeg;base64,"
MAX_ENCODINGS = 2


@dataclass(frozen=True)
class EncodingPolicy:
    target_bytes: int = 14_450_000
    accept_bytes: int = 14_700_000
    passthrough_bytes: int = 15_000_000
    min_ssim: float = 0.95
    min_psnr_db: float = 35.0
    threads: int = 3


@dataclass(frozen=True)
class SlowdownPolicy:
    slowdown: float = config.SLOWDOWN_FACTOR
    out_fps: int = config.SLOWDOWN_OUT_FPS
    max_width: int = config.SLOWDOWN_MAX_WIDTH
    max_bytes: int = config.SLOWDOWN_MAX_BYTES
    codec: str = "libx264/yuv420p"
    preset: str = "veryfast"


POLICY = EncodingPolicy()
SLOWDOWN_POLICY = SlowdownPolicy()


def protocol():
    return {
        **asdict(POLICY),
        "string_limit": STRING_LIMIT,
        "codec": "libx264/yuv420p",
        "method": "two_pass_average_bitrate",
        "max_encodings": MAX_ENCODINGS,
        "initial_preset": "slow",
        "size_retry_rate": "floor(rate*target_bytes*0.99/actual_bytes)",
        "quality_retry": "veryslow_at_original_target_rate",
        "retry_input": "original_silent_mp4",
        "slowdown_3x": asdict(SLOWDOWN_POLICY),
    }


class InlineMediaError(ValueError):
    """A deterministic media failure. Retrying the same judge request cannot repair it."""


def base64_chars(n):
    return 4 * ((n + 2) // 3)


def preflight(system, messages):
    """Check individual JSON strings, including the data URI prefix, before spending."""

    def check(label, size):
        if size > STRING_LIMIT:
            raise InlineMediaError(
                f"{label}: {size} characters exceeds inline limit {STRING_LIMIT}"
            )

    def check_text(label, text):
        if len(text) * 2 > STRING_LIMIT:
            check(label, len(text.encode("utf-16-le")) // 2)

    check_text("system", system)
    for message in messages:
        for block in message["content"]:
            if isinstance(block, VI.Video):
                check("video", base64_chars(block.path.stat().st_size))
            elif isinstance(block, Image):
                check("reference JPEG", len(JPEG_PREFIX) + base64_chars(len(block.jpeg)))
            else:
                check_text("text", block)


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _ffmpeg(args, *, verbose=False):
    result = subprocess.run(
        [
            media.ffmpeg(),
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-y",
            "-xerror",
            "-loglevel",
            "info" if verbose else "error",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stderr if verbose else result.stdout


@lru_cache(maxsize=1)
def _encoder_version():
    return _ffmpeg(["-version"]).splitlines()[0]


def _encode(source, output, rate, preset, threads):
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        prefix = Path(tmp)
        args = [
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-an",
            "-map_metadata",
            "-1",
            "-c:v",
            "libx264",
            "-threads",
            str(threads),
            "-preset",
            preset,
            "-b:v",
            str(rate),
            "-pix_fmt",
            "yuv420p",
            "-fps_mode",
            "passthrough",
            "-passlogfile",
            str(prefix / "pass"),
        ]
        _ffmpeg([*args, "-pass", "1", "-f", "null", "-"])
        staged = prefix / "video.mp4"
        _ffmpeg([*args, "-pass", "2", "-movflags", "+faststart", str(staged)])
        staged.replace(output)


def _frame_layout(path):
    manifest = _ffmpeg(
        [
            "-copyts",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-an",
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            "demux",
            "-f",
            "framecrc",
            "-",
        ]
    )
    match = re.search(r"^#tb 0: (\S+)", manifest, re.MULTILINE)
    if match is None:
        raise InlineMediaError("decoded video time base missing")
    timebase = Fraction(match[1])
    geometry = tuple(x for x in manifest.splitlines() if x.startswith(("#dimensions", "#sar")))
    frames = []
    for line in manifest.splitlines():
        if line.startswith("0,"):
            fields = line.split(",")
            frames.append((int(fields[2]) * timebase, int(fields[3]) * timebase, int(fields[4])))
    if not frames:
        raise InlineMediaError("could not verify decoded frame sequence")
    return geometry, frames


def _quality(source, output):
    log = _ffmpeg(
        [
            "-i",
            str(source),
            "-i",
            str(output),
            "-filter_complex",
            "[0:v][1:v]ssim;[0:v][1:v]psnr",
            "-an",
            "-f",
            "null",
            "-",
        ],
        verbose=True,
    )
    ssim = re.search(r"\bAll:([\d.]+)", log)
    psnr = re.search(r"\baverage:([\d.]+|inf)\b", log)
    if not (ssim and psnr):
        raise InlineMediaError("could not verify SSIM and PSNR")
    return float(ssim[1]), float(psnr[1])


def _save(path, record):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def _validate(video, output, attempt, policy, layout):
    if _digest(video.path) != video.sha256:
        raise InlineMediaError("silent source changed during encoding")
    size = output.stat().st_size
    attempt.update(bytes=size, sha256=_digest(output))
    if size > policy.accept_bytes:
        return "oversize"
    if layout != _frame_layout(output):
        raise InlineMediaError("frame geometry or timing changed")
    ssim, psnr = _quality(video.path, output)
    attempt.update(
        frame_timing_verified=True, ssim=ssim, psnr_db="inf" if math.isinf(psnr) else psnr
    )
    if ssim < policy.min_ssim or psnr < policy.min_psnr_db:
        return "quality"
    return "accepted"


def _prepared_video(video, output, attempt):
    if (
        not output.is_file()
        or output.stat().st_size != attempt["bytes"]
        or _digest(output) != attempt["sha256"]
    ):
        raise InlineMediaError("accepted inline video cache is missing or has changed")
    return replace(video, path=output, sha256=attempt["sha256"], silent_source_sha256=video.sha256)


def fit_silent_video(video, directory, policy=POLICY):
    """Caller holds the output-directory lock. Completed and failed decisions survive retries."""
    if video.path.stat().st_size <= policy.passthrough_bytes:
        return video

    folder = Path(directory) / "inline" / video.sha256
    folder.mkdir(parents=True, exist_ok=True)
    proof = folder / "receipt.json"
    if not proof.exists() and any(folder.glob("attempt-*.mp4")):
        raise InlineMediaError("inline video receipt missing; inspect the cached artifacts")
    identity = {
        "policy": {**protocol(), **asdict(policy)},
        "ffmpeg": _encoder_version(),
        "silent_source_sha256": video.sha256,
        "source_bytes": video.path.stat().st_size,
    }
    record = (
        json.loads(proof.read_text()) if proof.exists() else {"identity": identity, "attempts": []}
    )
    if record["identity"] != identity:
        raise InlineMediaError("inline preparation identity changed; use a new output directory")
    attempts = record["attempts"]
    if record.get("blocked"):
        raise InlineMediaError(record["blocked"])
    if attempts and attempts[-1]["outcome"] == "accepted":
        return _prepared_video(video, folder / f"attempt-{len(attempts)}.mp4", attempts[-1])

    initial_rate = int(policy.target_bytes * 8 * video.fps / video.frames)
    layout = _frame_layout(video.path)
    if len(layout[1]) != video.frames:
        raise InlineMediaError("silent input frame count changed")
    while True:
        if attempts and attempts[-1]["outcome"] == "started":
            attempt = attempts[-1]
            output = folder / f"attempt-{len(attempts)}.mp4"
            if output.exists():
                try:
                    attempt["outcome"] = _validate(video, output, attempt, policy, layout)
                except (InlineMediaError, OSError, subprocess.SubprocessError) as exc:
                    record["blocked"] = (
                        f"inline media verification failed: {type(exc).__name__}: {str(exc)[:240]}"
                    )
                    _save(proof, record)
                    raise InlineMediaError(record["blocked"]) from exc
                _save(proof, record)
                if attempt["outcome"] == "accepted":
                    return _prepared_video(video, output, attempt)
            else:
                attempt["outcome"] = "interrupted"
                _save(proof, record)

        if len(attempts) >= MAX_ENCODINGS:
            record["blocked"] = (
                f"inline preparation exhausted two encodings: {attempts[-1]['outcome']} ({proof.name})"
            )
            _save(proof, record)
            raise InlineMediaError(record["blocked"])

        rate, preset = initial_rate, "slow"
        if attempts:
            if attempts[-1]["outcome"] == "oversize":
                rate = initial_rate * policy.target_bytes * 99 // (attempts[-1]["bytes"] * 100)
            elif attempts[-1]["outcome"] == "quality":
                preset = "veryslow"
        attempt = {"outcome": "started", "bitrate": rate, "preset": preset, "passes": 2}
        attempts.append(attempt)
        _save(proof, record)
        try:
            _encode(
                video.path, folder / f"attempt-{len(attempts)}.mp4", rate, preset, policy.threads
            )
        except (OSError, subprocess.SubprocessError) as exc:
            record["blocked"] = (
                f"local inline encoder failed: {type(exc).__name__}: {str(exc)[:240]}"
            )
            _save(proof, record)
            raise InlineMediaError(record["blocked"]) from exc


def prepare_video(source, directory):
    """Prepare 1x silent MP4 for Request A."""
    try:
        return fit_silent_video(VI.silent_video(source, directory), directory)
    except InlineMediaError:
        raise
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise InlineMediaError(f"cannot prepare scoring video: {str(exc)[:240]}") from exc


def prepare_slowdown_video(source, directory, policy: SlowdownPolicy = SLOWDOWN_POLICY):
    """Prepare a silent slow-motion input for motion, quality and physics judgments."""
    try:
        silent = VI.silent_video(source, directory)
        folder = Path(directory) / "slowdown"
        folder.mkdir(parents=True, exist_ok=True)
        tag = f"{silent.sha256[:16]}_w{policy.max_width}_b{policy.max_bytes // 1000}k_s{policy.slowdown:.2f}_f{policy.out_fps}"
        dest = folder / f"{tag}.mp4"
        proof = folder / f"{tag}.json"
        identity = {"policy": asdict(policy), "silent_source_sha256": silent.sha256}
        if dest.is_file() and proof.is_file():
            rec = json.loads(proof.read_text(encoding="utf-8"))
            if (
                rec.get("identity") == identity
                and dest.stat().st_size <= policy.max_bytes
                and _digest(dest) == rec.get("sha256")
            ):
                return VI.Video(
                    dest,
                    rec["sha256"],
                    int(rec["frames"]),
                    float(rec["fps"]),
                    int(rec["width"]),
                    int(rec["height"]),
                    silent_source_sha256=silent.sha256,
                    slowdown=policy.slowdown,
                    out_fps=policy.out_fps,
                )
            raise InlineMediaError("slowdown video cache changed or mismatched")

        dur = max(0.5, silent.frames / max(silent.fps, 1.0))
        eff_dur = max(1.0, dur * policy.slowdown)
        vf_parts = []
        if silent.width > policy.max_width:
            vf_parts.append(f"scale={policy.max_width}:-2")
        if policy.out_fps is not None:
            vf_parts.append(f"fps={policy.out_fps}")
        if policy.slowdown != 1.0:
            vf_parts.append(f"setpts={policy.slowdown:.4f}*PTS")
        vf = ",".join(vf_parts)

        target_bps = int((policy.max_bytes * 0.80 * 8) / eff_dur)
        target_bps = max(300_000, min(target_bps, 6_000_000))
        with tempfile.TemporaryDirectory(dir=folder) as tmp_dir:
            tmp = Path(tmp_dir) / "slow.mp4"
            for attempt_scale in (1.0, 0.75, 0.55):
                bps = int(target_bps * attempt_scale)
                cmd = ["-i", str(silent.path), "-map", "0:v:0", "-an", "-map_metadata", "-1"]
                if vf:
                    cmd += ["-vf", vf]
                if policy.slowdown != 1.0:
                    cmd += ["-r", str(policy.out_fps)]
                cmd += [
                    "-c:v",
                    "libx264",
                    "-preset",
                    policy.preset,
                    "-b:v",
                    str(bps),
                    "-maxrate",
                    str(int(bps * 1.4)),
                    "-bufsize",
                    str(int(bps * 2)),
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(tmp),
                ]
                _ffmpeg(cmd)
                if tmp.stat().st_size <= policy.max_bytes:
                    info = media.probe(tmp)
                    digest = _digest(tmp)
                    tmp.replace(dest)
                    _save(
                        proof,
                        {
                            "identity": identity,
                            "sha256": digest,
                            "bytes": dest.stat().st_size,
                            "frames": info.frames,
                            "fps": info.fps,
                            "width": info.width,
                            "height": info.height,
                        },
                    )
                    return VI.Video(
                        dest,
                        digest,
                        info.frames,
                        info.fps,
                        info.width,
                        info.height,
                        silent_source_sha256=silent.sha256,
                        slowdown=policy.slowdown,
                        out_fps=policy.out_fps,
                    )
                tmp.unlink(missing_ok=True)
        raise InlineMediaError(f"failed to encode 3x slowdown video under {policy.max_bytes} bytes")
    except InlineMediaError:
        raise
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise InlineMediaError(f"cannot prepare 3x slowdown video: {str(exc)[:240]}") from exc
