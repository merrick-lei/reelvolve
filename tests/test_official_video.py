"""Exercise the official APIs without credentials or external network access."""

import base64
import json
from pathlib import Path

import httpx
import pytest

from reelvolve.config import Config, VideoModel
from reelvolve.inference.request import RequestInvalid
from reelvolve.models.video import Request, check_request, media, official
from reelvolve.models.video import generate as generate_video

ROOT = Path(__file__).resolve().parents[1]
ARK = "https://ark.cn-beijing.volces.com/api/v3"
H3 = "https://api.minimax.cn/v2"
MOVIE = "https://cdn.example.org/output.mp4?access=temp"


def install_service(monkeypatch, respond):
    monkeypatch.setenv("MINIMAX_API_KEY", "example-minimax")
    monkeypatch.setenv("ARK_API_KEY", "example-ark")
    monkeypatch.setenv("REELVOLVE_VIDEO_API_KEY", "example-http")
    monkeypatch.setattr(
        official, "_client", lambda: httpx.Client(transport=httpx.MockTransport(respond))
    )
    monkeypatch.setattr(official.API, "wait", lambda *args: None)


@pytest.mark.parametrize("name", ["minimax", "seedance", "seedance-2.6"])
def test_config_and_reference_order(monkeypatch, name, reference_image):
    monkeypatch.setenv("REELVOLVE_VIDEO_URL", "http://localhost:8000/generate")
    config = Config.load(ROOT / f"configs/{name}.yaml").video
    assert not config.endpoint and not config.uses_cvm
    inputs = Request(
        "Use [@Image2] before [@Image1], following [@Video1].",
        5,
        "16:9",
        "https://media.example.org/move.mp4",
        (reference_image, "https://media.example.org/style.png"),
    )
    payload = media.prepare(inputs, config)
    text, first, second, proxy = payload["content"]
    assert first["role"] == second["role"] == "reference_image"
    assert base64.b64decode(first["image_url"]["url"].split(",")[1]) == reference_image.read_bytes()
    assert second["image_url"]["url"].endswith("style.png")
    assert proxy == {
        "type": "video_url",
        "role": "reference_video",
        "video_url": {"url": inputs.proxy},
    }
    if name == "minimax":
        assert payload["resolution"] == "768P"
        assert (
            text["text"]
            == "Use reference image 2 before reference image 1, following reference video 1."
        )
        assert "omni_reference_task_type" not in payload
    else:
        assert payload["resolution"] == "720p"
        assert payload["omni_reference_task_type"] == "reference"
        assert text["text"] == "Use @图片2 before @图片1, following @视频1."


@pytest.mark.parametrize("name", ["minimax", "seedance"])
def test_text_only(name):
    config = VideoModel(backend=name)
    payload = media.prepare(Request("A lighthouse", 6, "9:16", None, ()), config)
    assert payload["content"] == [{"type": "text", "text": "A lighthouse"}]
    assert "omni_reference_task_type" not in payload


def test_remote_attachments_only_on_matching_backend(tmp_path):
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "prompt": "Match [@Image1] and follow [@Video1]",
                "duration_seconds": 6,
                "aspect_ratio": "16:9",
                "images": ["asset://portrait-123"],
                "proxy": "https://example.org/motion.mp4",
            }
        )
    )
    request = check_request(path, VideoModel(backend="seedance"))
    assert request.images == ("asset://portrait-123",)
    for backend in ("minimax", "cvm", "http"):
        with pytest.raises(RequestInvalid):
            Request.load(path, backend=backend)


def test_seedance_local_proxy_and_sanitized_receipt(monkeypatch, tmp_path):
    proxy = tmp_path / "proxy.mp4"
    proxy.write_bytes(b"test media")
    monkeypatch.setattr(media, "_check_video", lambda *_: None)
    plan = Request("Follow [@Video1]", 5, "16:9", proxy, ())
    calls = []

    def respond(req):
        calls.append(req.method)
        if req.url.host == "cdn.example.org":
            assert "authorization" not in req.headers
            return httpx.Response(200, content=b"video")
        assert req.headers["authorization"] == "Bearer example-ark"
        if req.url == ARK + "/files":
            assert req.method == "POST"
            assert b'name="purpose"\r\n\r\nagent' in req.content
            assert proxy.read_bytes() in req.content
            return httpx.Response(200, json={"id": "file-1", "status": "processing"})
        if req.url == ARK + "/files/file-1":
            if len(calls) == 2:
                return httpx.Response(200, json={"id": "file-1", "status": "processing"})
            return httpx.Response(
                200,
                json={
                    "id": "file-1",
                    "status": "active",
                    "download_url": "https://example.org/signed?secret=temporary",
                },
            )
        if req.url == ARK + "/contents/generations/tasks":
            data = json.loads(req.content)
            assert (
                data["content"][-1]["video_url"]["url"]
                == "https://example.org/signed?secret=temporary"
            )
            assert data["omni_reference_task_type"] == "reference"
            return httpx.Response(200, json={"id": "cgt-123"})
        assert req.url == ARK + "/contents/generations/tasks/cgt-123"
        return httpx.Response(
            200, json={"id": "cgt-123", "status": "succeeded", "content": {"video_url": MOVIE}}
        )

    install_service(monkeypatch, respond)
    receipt = tmp_path / "final.task.json"
    result = official.render(plan, VideoModel(backend="seedance"), tmp_path / "video.mp4", receipt)
    assert result == "cgt-123"
    assert calls == ["POST", "GET", "GET", "POST", "GET", "GET"]
    data = receipt.read_text()
    assert json.loads(data)["file_id"] == "file-1"
    assert all(term not in data for term in ("secret", "temp", "example-ark", "http", "base64"))


@pytest.mark.parametrize("region,origin", [("cn", H3), ("global", "https://api.minimax.io/v2")])
def test_h3_recovery_after_download_error(monkeypatch, tmp_path, region, origin):
    cfg = VideoModel(backend="minimax", minimax_region=region)
    plan = Request("A bell", 5, "16:9", None, ())
    calls = []

    def respond(req):
        calls.append(req.method)
        if req.url == MOVIE:
            assert "authorization" not in req.headers
            if len(calls) == 5:
                raise httpx.ReadTimeout("private", request=req)
            return httpx.Response(200, content=b"video")
        assert req.headers["authorization"] == "Bearer example-minimax"
        if req.method == "POST":
            assert req.url == origin + "/video_generation"
            return httpx.Response(200, json={"task_id": "123"})
        assert req.url == origin + "/query/video_generation/123"
        status = {2: "queued", 3: "running"}.get(len(calls), "succeeded")
        return httpx.Response(
            200, json={"task": {"id": "123", "status": status, "content": {"url": MOVIE}}}
        )

    install_service(monkeypatch, respond)
    record = tmp_path / "video.task.json"
    video = tmp_path / "video.mp4"
    with pytest.raises(RuntimeError, match="download failed"):
        official.render(plan, cfg, video, record)
    assert not video.exists()
    with pytest.raises(ValueError, match="different request"):
        official.render(Request("New", 5, "16:9", None, ()), cfg, video, record)
    assert official.render(plan, cfg, video, record) == "123"
    assert calls == ["POST", "GET", "GET", "GET", "GET", "GET", "GET"]
    assert video.read_bytes() == b"video"


@pytest.mark.parametrize("state", ["failed", "expired", "cancelled"])
def test_terminal_status_never_resubmits(monkeypatch, tmp_path, state):
    calls = []

    def respond(req):
        calls.append(req.method)
        if req.method == "POST":
            return httpx.Response(200, json={"id": "cgt-123"})
        return httpx.Response(
            200, json={"id": "cgt-123", "status": state, "error": {"message": "private"}}
        )

    install_service(monkeypatch, respond)
    for _ in range(2):
        with pytest.raises(RuntimeError, match=state):
            official.render(
                Request("A bell", 5, "1:1", None, ()),
                VideoModel(backend="seedance"),
                tmp_path / "out.mp4",
                tmp_path / "out.task.json",
            )
    assert calls == ["POST", "GET"]


def test_ambiguous_submission_never_repeats(monkeypatch, tmp_path):
    calls = []

    def respond(req):
        calls.append(req.method)
        raise httpx.ReadTimeout("secret", request=req)

    install_service(monkeypatch, respond)
    for _ in range(2):
        with pytest.raises(RuntimeError) as error:
            official.render(
                Request("A bell", 5, "1:1", None, ()),
                VideoModel(backend="minimax"),
                tmp_path / "out.mp4",
                tmp_path / "out.task.json",
            )
        assert "secret" not in str(error.value)
    assert calls == ["POST"]


def test_missing_provider_key_prevents_submission(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REELVOLVE_VIDEO_API_KEY", "generic-only")
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="ARK_API_KEY"):
        generate_video(tmp_path / "plan.json", VideoModel(backend="seedance"), tmp_path / "out.mp4")
    assert not (tmp_path / "out.task.json").exists()


@pytest.mark.parametrize("provider,size", [("minimax", "720p"), ("seedance", "768P")])
def test_invalid_resolution(provider, size):
    with pytest.raises(ValueError):
        VideoModel(backend=provider, resolution=size).check_options()
