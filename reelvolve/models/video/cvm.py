"""Use a separate CodeVideoModel installation for local H3 generation."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import imageio_ffmpeg

from reelvolve.config import VideoModel
from reelvolve.data.task import FPS
from reelvolve.inference.renderer import check_video, video_info

from . import Request


def installation():
    names = ("CVM_ROOT", "CVM_PYTHON", "H3_MODEL_ROOT")
    if not all(os.getenv(name) for name in names):
        raise ValueError("Set CVM_ROOT, CVM_PYTHON and H3_MODEL_ROOT on the GPU host.")
    root, python, weights = (Path(os.environ[name]).expanduser().absolute() for name in names)
    if not (root / "inference" / "generate_video.py").is_file():
        raise ValueError("CVM_ROOT must contain inference/generate_video.py.")
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("CVM_PYTHON must point to the executable in the GPU environment.")
    if not weights.is_dir():
        raise ValueError("H3_MODEL_ROOT must point to the downloaded model directory.")
    return root, python, weights


def conditioning_frames(duration: int) -> int:
    """Align to the H3 VAE grid (17n + 5) without exceeding its 15-second ceiling."""
    if type(duration) is not int or not 5 <= duration <= 15:
        raise ValueError("Self-hosted H3 requires an integer duration from 5 to 15 seconds.")
    frames = duration * FPS
    aligned = frames + (5 - frames) % 17
    return aligned if aligned <= 15 * FPS else aligned - 17


def check_proxy(source: Path, duration: int) -> None:
    conditioning_frames(duration)
    try:
        check_video(source, {"fps": FPS, "width": 960, "height": 544, "frames": duration * FPS})
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(
            f"Expected a silent {duration}-second H.264 proxy at 960×544 and {FPS} fps."
        ) from exc


def prepare_proxy(source: Path, target: Path, duration: int = 5) -> int:
    """Preserve the full proxy timeline and adapt its length to the model."""
    check_proxy(source, duration)
    frames = conditioning_frames(duration)
    extra = frames - duration * FPS
    if extra == 0:
        shutil.copyfile(source, target)
        return frames
    if extra > 0:
        transform = f"tpad=stop_mode=clone:stop={extra}"
    else:
        # A 15-second proxy fits 345 native frames. Sample the whole shot at
        # 23 fps and present those frames to the model at 24 fps.
        transform = f"fps={frames}/{duration},settb=1/{FPS},setpts=N"
    subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(source),
            "-vf",
            transform,
            "-r",
            str(FPS),
            "-frames:v",
            str(frames),
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "1",
            str(target),
        ],
        check=True,
        timeout=120,
    )
    check_video(target, {"fps": FPS, "width": 960, "height": 544, "frames": frames})
    return frames


def finish_video(generated: Path, output: Path, duration: int) -> None:
    """Remove conditioning padding or restore the original video and audio timing."""
    native = conditioning_frames(duration)
    target = duration * FPS
    info = video_info(generated)
    if info["frames"] != native or info["fps"] != FPS:
        raise RuntimeError(f"Expected {native} frames at {FPS} fps from self-hosted H3.")
    filters = []
    if native < target:
        filters = [
            "-vf",
            f"settb=1/{native},setpts=N*{duration},fps={FPS}",
        ]
        if info["audio"]:
            filters += ["-af", f"atempo={native / target},apad,atrim=duration={duration}"]
    subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(generated),
            *filters,
            "-t",
            str(duration),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(output),
        ],
        check=True,
        timeout=120,
    )
    check_output(output, duration)


def check_output(path: Path, duration: int) -> None:
    info = video_info(path)
    if info["frames"] != duration * FPS or info["fps"] != FPS:
        raise RuntimeError(f"Expected {duration * FPS} frames at {FPS} fps from self-hosted H3.")


def render(request: Request, config: VideoModel, output: Path):
    """Run the single-reference H3 model once for the entire shot."""
    if request.ratio != "16:9" or len(request.images) != 1 or request.proxy is None:
        raise ValueError("The CVM backend requires a 16:9 proxy and one selected image.")
    conditioning_frames(request.duration)
    root, python, weights = installation()
    with TemporaryDirectory(prefix="h3-") as tmp:
        folder = Path(tmp).resolve()
        prompt, proxy, generated = (
            folder / "prompt.txt",
            folder / "input.mp4",
            folder / "output.mp4",
        )
        frames = prepare_proxy(request.proxy, proxy, request.duration)
        prompt.write_text(request.prompt, encoding="utf-8")
        if frames == 124:
            entrypoint = ["-m", "inference.generate_video"]
        else:
            entrypoint = [
                "-I",
                str(Path(__file__).with_name("_cvm_worker.py").resolve()),
                str(frames),
            ]
        command = [
            str(python),
            *entrypoint,
            "--code-video",
            str(proxy),
            "--reference-image",
            str(request.images[0].resolve()),
            "--prompt-file",
            str(prompt),
            "--model-root",
            str(weights),
            "--output",
            str(generated),
            "--text-device",
            os.getenv("H3_TEXT_DEVICE", "cuda:1"),
            "--generation-device",
            os.getenv("H3_GENERATION_DEVICE", "cuda:0"),
        ]
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("REELVOLVE_") and key not in {"MINIMAX_API_KEY", "ARK_API_KEY"}
        }
        env.pop("PYTHONPATH", None)
        env["PATH"] = os.pathsep.join([str(python.parent), env.get("PATH", "")])
        subprocess.run(command, cwd=root, env=env, check=True, timeout=config.timeout_seconds)
        finish_video(generated, output, request.duration)
