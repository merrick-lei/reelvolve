"""Check the public endpoint contracts, request budgets and error handling."""

import json

import httpx
import pytest

from reelvolve.config import Config, LanguageModel, Limits, VideoModel
from reelvolve.models.llm.client import Client, ModelError
from reelvolve.models.video import Request, generate
from reelvolve.models.video import http as video_http


def test_env_overrides_settings(tmp_path, monkeypatch):
    file = tmp_path / "settings.yaml"
    file.write_text("llm:\n  model: default\n")
    monkeypatch.setenv("REELVOLVE_LLM_MODEL", "custom")
    monkeypatch.setenv("REELVOLVE_LLM_API_KEY", "separate")
    config = Config.load(file)
    assert config.llm.model == "custom"
    assert "separate" not in config.model_dump_json()
    file.write_text("llm:\n  api_key: invalid-secret-value\n")
    with pytest.raises(ValueError) as error:
        Config.load(file)
    assert "invalid-secret-value" not in str(error.value)


@pytest.mark.parametrize("protocol", ["responses", "chat_completions"])
def test_language_model_budget_and_request(protocol, monkeypatch):
    llm = LanguageModel(protocol=protocol, base_url="https://example.org/v1", model="custom")
    client = Client(llm, Limits(minutes=10, max_requests=1))
    monkeypatch.setenv("REELVOLVE_LLM_API_KEY", "example")
    calls = []

    def respond(url, json, headers, **kwargs):
        calls.append(url)
        assert headers["Authorization"] == "Bearer example"
        assert json["model"] == "custom" and json["stream"] is False
        if protocol == "responses":
            assert json["store"] is False
            assert len(json["input"]) == 1
            assert [p["type"] for p in json["input"][0]["output"]] == ["input_text", "input_image"]
            return httpx.Response(200, json={"output": [{}], "usage": {"total_tokens": 21}})
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop"}], "usage": {"total_tokens": 21}}
        )

    monkeypatch.setattr(httpx, "post", respond)
    payload = (
        {"messages": []}
        if protocol == "chat_completions"
        else {
            "input": [
                {"type": "function_call_output", "call_id": "1", "output": part}
                for part in (
                    "Preview",
                    [{"type": "input_image", "image_url": "data:image/png;base64,AA=="}],
                )
            ]
        }
    )
    client.complete(payload)
    with pytest.raises(ModelError):
        client.complete(payload)
    assert calls == [llm.base_url + llm.path]
    assert client.total_tokens == 21


def test_no_retry_or_provider_body_in_error(monkeypatch):
    client = Client(LanguageModel(), Limits(minutes=1, max_requests=5))
    monkeypatch.setattr(
        httpx, "post", lambda *a, **kw: httpx.Response(401, text="private response")
    )
    for _ in range(2):
        with pytest.raises(ModelError, match="401") as error:
            client.complete({})
        assert "private response" not in str(error.value)
    assert client.requests == 1


def test_video_upload_contains_only_requested_parts(tmp_path, monkeypatch, reference_image):
    cfg = VideoModel(endpoint="https://example.org/generate")
    monkeypatch.setenv("REELVOLVE_VIDEO_API_KEY", "video-only")
    monkeypatch.setenv("REELVOLVE_LLM_API_KEY", "language-only")

    def respond(request):
        body = request.read()
        assert request.headers["Authorization"] == "Bearer video-only"
        assert b"language-only" not in body and str(reference_image.parent).encode() not in body
        assert body.count(b'name="image"') == 1 and b'name="proxy"' not in body
        return httpx.Response(200, headers={"Content-Type": "video/mp4"}, content=b"payload")

    with httpx.Client(transport=httpx.MockTransport(respond)) as local:

        def stream(*args, **kwargs):
            kwargs.pop("trust_env")
            return local.stream(*args, **kwargs)

        monkeypatch.setattr(httpx, "stream", stream)
        dest = tmp_path / "clip.mp4"
        video_http.render(Request("A bell", 5, "16:9", None, (reference_image,)), cfg, dest)
        assert dest.read_bytes() == b"payload"


def test_generation_requires_new_destination(tmp_path):
    dest = tmp_path / "final.mp4"
    dest.write_bytes(b"keep")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "prompt": "A bell",
                "duration_seconds": 5,
                "aspect_ratio": "16:9",
                "images": [],
                "proxy": None,
            }
        )
    )
    with pytest.raises(FileExistsError):
        generate(request, VideoModel(endpoint="https://example.org/generate"), dest)
    assert dest.read_bytes() == b"keep"
