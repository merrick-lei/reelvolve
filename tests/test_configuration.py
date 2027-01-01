"""Configuration precedence and the documented entry points."""

import os
from pathlib import Path

import pytest

from reelvolve.config import Config, VideoModel, env_value
from reelvolve.models.video.official import api_key

ROOT = Path(__file__).resolve().parents[1]


def test_presets_share_the_official_backend():
    single = Config.load(ROOT / "configs/example.yaml")
    full = Config.load(ROOT / "configs/evolution.yaml")
    inference = Config.load(ROOT / "configs/minimax.yaml")
    assert single.video == full.video == inference.video
    assert single.video.backend == "minimax"
    assert (single.evolution.rounds, full.evolution.rounds) == (1, 7)
    assert Config.load(ROOT / "configs/inference.yaml").video == inference.video
    assert Config.load().video == Config().video == VideoModel() == inference.video
    assert Config.load(ROOT / "configs/http.yaml").video.backend == "http"
    assert VideoModel(endpoint="http://localhost:8000/generate").backend == "http"
    assert Config.load(ROOT / "configs/h3-local.yaml").video.backend == "cvm"


@pytest.mark.parametrize("value", ['""', '"   "', "null"])
def test_blank_endpoint_does_not_select_http(tmp_path, monkeypatch, value):
    path = tmp_path / "video.yaml"
    url = "http://localhost:8000/generate"
    monkeypatch.setenv("REELVOLVE_VIDEO_URL", url)
    path.write_text(f"video: {{endpoint: {value}}}")
    assert Config.load(path).video == VideoModel(backend="minimax", resolution="768P")
    path.write_text(f"video: {{backend: seedance, endpoint: {value}}}")
    assert Config.load(path).video == VideoModel(backend="seedance")
    path.write_text(f"video: {{backend: http, endpoint: {value}}}")
    assert Config.load(path).video == VideoModel(backend="http", endpoint=url)
    path.write_text(f"video: {{profile: cvm, endpoint: {value}}}")
    assert Config.load(path).video == VideoModel(backend="http", profile="cvm", endpoint=url)


def test_blank_template_preserves_yaml(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    template = (ROOT / ".env.example").read_text()
    Path(".env").write_text(template)
    for line in template.splitlines():
        if line.endswith("="):
            monkeypatch.setenv(line[:-1], "  ")
    cfg = Path("custom.yaml")
    cfg.write_text(
        "llm: {base_url: 'https://example.org/v1', model: production}\n"
        "improver: {model: improve}\n"
        "judge: {model: score}\n"
        "video: {backend: http, endpoint: 'https://example.org/generate'}\n"
    )
    settings = Config.load(cfg)
    assert settings.llm.base_url == "https://example.org/v1"
    assert settings.llm.model == "production"
    assert settings.judge.model == "score"
    assert settings.improver.model == "improve"
    assert settings.video.endpoint == "https://example.org/generate"


@pytest.mark.parametrize(
    "role,field", [("LLM", "llm"), ("JUDGE", "judge"), ("IMPROVER", "improver")]
)
def test_role_precedence(tmp_path, monkeypatch, role, field):
    monkeypatch.chdir(tmp_path)
    prefix = f"REELVOLVE_{role}"
    monkeypatch.setenv(prefix + "_BASE_URL", "")
    monkeypatch.delenv(prefix + "_MODEL", raising=False)
    path = Path("model.yaml")
    path.write_text(f"{field}: {{model: yaml-model}}")
    Path(".env").write_text(
        f"{prefix}_BASE_URL=https://example.org/v1/\n{prefix}_MODEL=file-model\n"
    )
    model = getattr(Config.load(path), field)
    assert model.base_url == "https://example.org/v1"
    assert model.model == "file-model"
    monkeypatch.setenv(prefix + "_MODEL", "shell-model")
    assert getattr(Config.load(path), field).model == "shell-model"


def test_keys_are_local_and_not_exported(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in (
        "MINIMAX_API_KEY",
        "ARK_API_KEY",
        "REELVOLVE_VIDEO_URL",
        "REELVOLVE_VIDEO_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    Path(".env").write_text(
        "MINIMAX_API_KEY=file-key\nARK_API_KEY='ark#example'\n"
        "REELVOLVE_VIDEO_URL=http://localhost:8000/generate\n"
        "REELVOLVE_VIDEO_API_KEY=server-token\n"
    )
    assert api_key(VideoModel(backend="minimax")) == "file-key"
    assert api_key(VideoModel(backend="seedance")) == "ark#example"
    assert env_value("REELVOLVE_VIDEO_API_KEY") == "server-token"
    assert (
        Config.load(ROOT / "configs/http.yaml").video.endpoint == "http://localhost:8000/generate"
    )
    assert Config.load().video.endpoint == ""
    assert Config.load(ROOT / "configs/minimax.yaml").video.endpoint == ""
    assert "MINIMAX_API_KEY" not in os.environ
    assert "file-key" not in Config.load().model_dump_json()
    monkeypatch.setenv("MINIMAX_API_KEY", "shell-key")
    assert api_key(VideoModel(backend="minimax")) == "shell-key"
    child = tmp_path / "child"
    child.mkdir()
    monkeypatch.chdir(child)
    assert env_value("REELVOLVE_VIDEO_API_KEY") == ""
