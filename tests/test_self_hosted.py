"""Exercise H3 frame alignment and the local and HTTP adapters without model weights."""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import imageio_ffmpeg
import pytest

from reelvolve.config import Config, VideoModel
from reelvolve.data.task import Task
from reelvolve.inference.renderer import video_info
from reelvolve.models.video import Request, check_request, cvm
from reelvolve.models.video.server import create_app

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("seconds", range(5, 16))
def test_h3_durations(seconds):
    frames = cvm.conditioning_frames(seconds)
    assert 120 <= frames <= 360 and frames % 17 == 5
    if seconds == 15:
        assert frames == 345
    else:
        assert 0 <= frames - 24 * seconds < 17
    VideoModel(backend="cvm").check_inputs(seconds, "16:9", ["image.png"])


@pytest.mark.parametrize("duration", [True, 4, 5.5, 16, "15"])
def test_h3_rejects_unsupported_durations(duration):
    with pytest.raises(ValueError):
        cvm.conditioning_frames(duration)
    with pytest.raises(ValueError):
        VideoModel(profile="cvm").check_inputs(duration, "16:9", ["image.png"])


def test_h3_accepts_the_bundled_task():
    task = Task.load(ROOT / "examples/001/task.json")
    config = Config.load(ROOT / "configs/h3.yaml")
    config.video.check_inputs(task.duration, task.ratio, task.references)
    with pytest.raises(ValueError):
        config.video.check_inputs(task.duration, "9:16", task.references)
    with pytest.raises(ValueError):
        config.video.check_inputs(task.duration, task.ratio, [])


def make_proxy(path, seconds):
    # A contrasting final frame makes truncation visible even on a nearly static clip.
    subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            f"color=blue:s=960x544:r=24:d={seconds}",
            "-vf",
            f"drawbox=w=iw:h=ih:c=yellow:t=fill:enable='eq(n,{24 * seconds - 1})'",
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        timeout=30,
    )


@pytest.mark.parametrize("duration", [5, 8, 12, 15])
def test_proxy_round_trip(tmp_path, duration):
    source = tmp_path / "source.mp4"
    proxy = tmp_path / "condition.mp4"
    output = tmp_path / "result.mp4"
    make_proxy(source, duration)
    before = source.read_bytes()
    count = cvm.prepare_proxy(source, proxy, duration)
    assert count == cvm.conditioning_frames(duration)
    assert source.read_bytes() == before
    cvm.finish_video(proxy, output, duration)
    pixels = subprocess.check_output(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-v",
            "error",
            "-i",
            str(output),
            "-vf",
            "scale=1:1:flags=area",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        timeout=30,
    )
    assert len(pixels) == duration * 24 * 3
    assert pixels[2] > 220 and pixels[-2] > 220 and pixels[-1] < 35


def test_http_duration_and_proxy_validation(tmp_path, monkeypatch, reference_image):
    source = tmp_path / "proxy.mp4"
    make_proxy(source, 15)
    meta = {
        "model": "MiniMax-H3",
        "prompt": "Follow [@Video1].",
        "duration_seconds": 15,
        "aspect_ratio": "16:9",
        "image_count": 1,
        "use_proxy": True,
    }
    calls = []

    def generate(request, config, output):
        calls.append(request.duration)
        shutil.copyfile(request.proxy, output)

    monkeypatch.setattr(cvm, "render", generate)

    async def check_service():
        transport = httpx.ASGITransport(app=create_app("local-token"))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:

            async def send(seconds, token="local-token"):
                return await client.post(
                    "/generate",
                    headers={"Authorization": f"Bearer {token}"},
                    data={"request": json.dumps(dict(meta, duration_seconds=seconds))},
                    files={
                        "image": ("image.png", reference_image.read_bytes(), "image/png"),
                        "proxy": ("proxy.mp4", source.read_bytes(), "video/mp4"),
                    },
                )

            assert (await send(15, "wrong")).status_code == 401
            assert (await send(16)).status_code == 422
            assert (await send(5)).status_code == 422
            response = await send(15)
            assert response.status_code == 200 and response.content == source.read_bytes()
            assert calls == [15]

    asyncio.run(check_service())

    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "prompt": meta["prompt"],
                "duration_seconds": 5,
                "aspect_ratio": "16:9",
                "images": [reference_image.name],
                "proxy": source.name,
            }
        )
    )
    with pytest.raises(ValueError, match="proxy"):
        check_request(path, VideoModel(profile="cvm"))


def test_worker_sets_frame_count_before_import(tmp_path, monkeypatch, reference_image):
    # The external CLI reads the frame count at import time.
    for mod in ("cvm", "inference", "weights"):
        (tmp_path / mod).mkdir()
    (tmp_path / "cvm/__init__.py").write_text("WIDTH, HEIGHT, FPS, FRAMES = 960, 544, 24, 124\n")
    (tmp_path / "inference/__init__.py").write_text("")
    (tmp_path / "inference/generate_video.py").write_text(
        "from cvm import FRAMES\n"
        "import shutil\n"
        "def main(args):\n"
        "    assert FRAMES == 345\n"
        "    shutil.copyfile(args[args.index('--code-video')+1],args[args.index('--output')+1])\n"
    )
    monkeypatch.setenv("CVM_ROOT", str(tmp_path))
    monkeypatch.setenv("CVM_PYTHON", sys.executable)
    monkeypatch.setenv("H3_MODEL_ROOT", str(tmp_path / "weights"))
    source = tmp_path / "proxy.mp4"
    make_proxy(source, 15)
    out = tmp_path / "out.mp4"
    cvm.render(
        Request("Follow [@Video1].", 15, "16:9", source, (reference_image,)),
        VideoModel(backend="cvm"),
        out,
    )
    assert video_info(out)["frames"] == 360
    assert (tmp_path / "cvm/__init__.py").read_text().endswith("24, 124\n")
