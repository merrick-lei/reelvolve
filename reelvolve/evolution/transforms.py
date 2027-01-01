"""Controlled transformations of development proxies."""

from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path

from ..inference.renderer import FFMPEG
from ..inference.renderer import video_info as _ffmpeg_info

NAMES = (
    "grayscale",
    "saturation",
    "hue_shift",
    "brightness",
    "posterize",
    "blur",
    "trim",
    "speed",
    "reverse",
    "freeze",
    "crop",
    "scale",
    "mask",
)


class TransformError(ValueError):
    pass


def video_info(path):
    result = _ffmpeg_info(Path(path))
    if not result.get("width") or not result.get("fps") or not result.get("frames"):
        raise TransformError("video must be decodable with dimensions, fps and frames")
    result["duration"] = result["frames"] / result["fps"]
    return result


def number(value, low, high, name):
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise TransformError(f"{name} must be a finite number in [{low}, {high}]")
    return float(value)


def rectangle(value, name):
    if not isinstance(value, list) or len(value) != 4:
        raise TransformError(f"{name} needs [x, y, w, h] normalized fractions")
    x, y, w, h = [number(v, 0, 1, name) for v in value]
    if w <= 0 or h <= 0 or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
        raise TransformError(f"{name} rectangle must lie inside the frame")
    return x, y, w, h


def plan(value, info):
    steps = value if isinstance(value, list) else [value]
    if not steps:
        raise TransformError("provide at least one ordered transform")
    duration = info["duration"]
    base_duration = duration
    result = []
    for step in steps:
        if not isinstance(step, dict) or not step:
            raise TransformError("each transform must be an object")
        keys = set(step)
        if keys <= {"brightness", "contrast"}:
            kind = "brightness"
            params = {
                "brightness": number(step.get("brightness", 0), -1, 1, "brightness"),
                "contrast": number(step.get("contrast", 1), 0, 3, "contrast"),
            }
        elif len(keys) != 1 or next(iter(keys)) not in NAMES:
            raise TransformError("unknown transform or combined keys; use an ordered list")
        else:
            kind, arg = next(iter(step.items()))
            params = arg
            if kind in ("grayscale", "reverse"):
                if arg is not True:
                    raise TransformError(f"{kind} must be true")
            elif kind == "saturation":
                params = number(arg, 0, 3, kind)
            elif kind == "hue_shift":
                params = number(arg, -360, 360, kind)
            elif kind == "posterize":
                if isinstance(arg, bool) or not isinstance(arg, int) or not 2 <= arg <= 256:
                    raise TransformError("posterize levels must be an integer in [2, 256]")
            elif kind == "blur":
                params = number(arg, 0, min(30, min(info["width"], info["height"]) / 2), kind)
            elif kind in ("trim", "freeze"):
                if not isinstance(arg, list) or len(arg) != 2:
                    raise TransformError(f"{kind} needs [start, end]")
                a, b = [number(v, 0, duration, kind) for v in arg]
                if a >= b:
                    raise TransformError(f"{kind}: start must be before end")
                if kind == "trim":
                    duration = b - a
                params = [a, b]
            elif kind == "speed":
                params = number(arg, 0.25, 4, kind)
                duration = min(base_duration, duration / params)
            elif kind in ("crop", "mask"):
                params = list(rectangle(arg, kind))
                if kind == "crop" and (
                    params[2] * info["width"] < 2 or params[3] * info["height"] < 2
                ):
                    raise TransformError("crop must contain at least 2×2 pixels")
            elif kind == "scale":
                params = number(arg, 0.25, 4, kind)
        if duration < 2 - 1e-6 or duration > base_duration + 1e-6:
            raise TransformError(
                "transformed duration must be 2 seconds to original proxy duration"
            )
        result.append((kind, params, duration))
    return result


def apply(src, dest, transforms):
    src, dest = Path(src), Path(dest)
    info = video_info(src)
    steps = plan(transforms, info)
    w, h, fps = info["width"], info["height"], info["fps"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="proxy-transform-", dir=dest.parent) as temporary:
        current = src
        for i, (kind, arg, seconds) in enumerate(steps):
            output = Path(temporary) / f"{i}.mp4"
            complex_filter = None
            if kind == "grayscale":
                vf = "hue=s=0"
            elif kind == "saturation":
                vf = f"hue=s={arg}"
            elif kind == "hue_shift":
                vf = f"hue=h={arg}"
            elif kind == "brightness":
                vf = f"eq=brightness={arg['brightness']}:contrast={arg['contrast']}"
            elif kind == "posterize":
                unit = 255 / (arg - 1)
                expr = f"floor(val/{unit}+0.5)*{unit}"
                vf = f"format=rgb24,lutrgb=r='{expr}':g='{expr}':b='{expr}'"
            elif kind == "blur":
                vf = f"boxblur=lr={arg}:lp=1:cr=0:cp=0"
            elif kind == "trim":
                vf = f"trim=start={arg[0]}:end={arg[1]},setpts=PTS-STARTPTS"
            elif kind == "speed":
                vf = f"setpts=(PTS-STARTPTS)/{arg}"
            elif kind == "reverse":
                vf = "reverse,setpts=PTS-STARTPTS"
            elif kind == "freeze":
                last = video_info(current)["frames"] - 1
                start = min(last, round(arg[0] * fps))
                end = max(start, min(last, round(arg[1] * fps) - 1))
                complex_filter = (
                    f"[0:v]split[a][b];[a][b]freezeframes=first={start}:last={end}:replace={start}"
                )
                vf = "null"
            elif kind == "crop":
                x, y, cw, ch = arg
                if cw * w < 2 or ch * h < 2:
                    raise TransformError("crop must contain at least 2×2 pixels")
                vf = f"crop=w={max(2, 2 * round(cw * w / 2))}:h={max(2, 2 * round(ch * h / 2))}:x={round(x * w)}:y={round(y * h)},scale={w}:{h}"
            elif kind == "scale":
                sw, sh = max(2, 2 * round(w * arg / 2)), max(2, 2 * round(h * arg / 2))
                vf = f"scale={sw}:{sh},scale={w}:{h}"
            else:
                x, y, cw, ch = arg
                vf = f"drawbox=x={x * w}:y={y * h}:w={cw * w}:h={ch * h}:color=black:t=fill"
            tail = f"fps={fps},scale={w}:{h},setsar=1,format=yuv420p"
            filters = (
                ["-filter_complex", complex_filter + "," + tail]
                if complex_filter
                else ["-vf", vf + "," + tail]
            )
            command = [
                FFMPEG,
                "-v",
                "error",
                "-y",
                "-i",
                str(current),
                *filters,
                "-an",
                "-t",
                str(seconds),
                "-c:v",
                "libx264",
                "-threads",
                "1",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                str(output),
            ]
            try:
                subprocess.run(command, check=True, capture_output=True, timeout=300)
            except subprocess.CalledProcessError as e:
                raise TransformError(e.stderr.decode(errors="replace")[-1000:]) from None
            actual = video_info(output)
            if not 2 - 1e-6 <= actual["duration"] <= info["duration"] + 1e-6:
                raise TransformError(
                    "encoded duration must stay between 2 seconds and the original proxy"
                )
            if (
                kind not in ("trim", "speed")
                and abs(actual["duration"] - video_info(current)["duration"]) > 1e-3
            ):
                raise TransformError("this transform must preserve duration")
            if (actual["width"], actual["height"]) != (w, h) or abs(
                actual["duration"] - seconds
            ) > 1 / fps + 0.001:
                raise TransformError("transform output dimensions/duration do not match the plan")
            current = output
        dest.write_bytes(current.read_bytes())
    return video_info(dest)


def validate_custom(path, original):
    info = video_info(path)
    ref = video_info(original)
    if (info["width"], info["height"]) != (ref["width"], ref["height"]) or abs(
        info["duration"] - ref["duration"]
    ) > 1e-3:
        raise TransformError(
            "custom proxy must have the same size and duration as the source proxy"
        )
    return info
