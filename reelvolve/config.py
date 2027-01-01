"""Read inference settings without storing API credentials in configuration files."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    ValidationError,
    model_validator,
)


def env_value(name: str, default: str = "") -> str:
    """Resolve one setting without exporting file contents to the process environment."""
    value = os.getenv(name, "").strip()
    if value:
        return value
    path = Path.cwd() / ".env"
    if path.is_file():
        value = dotenv_values(path, interpolate=False).get(name)
        if value and value.strip():
            return value.strip()
    return default


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, allow_inf_nan=False)


def check_url(url: str, name: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"Set {name} to an HTTP(S) URL without credentials, query or fragment.")


class LanguageModel(Settings):
    base_url: str = ""
    model: str = ""
    protocol: Literal["chat_completions", "responses"] = "chat_completions"
    reasoning_effort: str | None = None
    max_output_tokens: PositiveInt = 16384
    context_limit: PositiveInt = 96000
    timeout_seconds: PositiveInt = 600

    def check(self, role="LLM"):
        check_url(self.base_url, f"REELVOLVE_{role}_BASE_URL")
        if not self.model.strip():
            raise ValueError(f"Set REELVOLVE_{role}_MODEL to the model served by your endpoint.")

    @property
    def path(self):
        return "/responses" if self.protocol == "responses" else "/chat/completions"


class VideoModel(Settings):
    backend: Literal["http", "cvm", "minimax", "seedance"] = "minimax"
    profile: Literal["general", "cvm"] = "general"
    endpoint: str = ""
    model: str = "MiniMax-H3"
    resolution: str = "768P"
    timeout_seconds: PositiveInt = 3600

    minimax_region: Literal["cn", "global"] = "cn"
    generate_audio: bool = True
    poll_interval_seconds: PositiveInt = 10

    @model_validator(mode="before")
    @classmethod
    def provider_defaults(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            endpoint = data.get("endpoint")
            if endpoint is None or (isinstance(endpoint, str) and not endpoint.strip()):
                data.pop("endpoint", None)
            if "endpoint" in data or data.get("profile") == "cvm":
                data.setdefault("backend", "http")
            if data.get("backend") == "seedance":
                data.setdefault("model", "doubao-seedance-2-5-260628")
            if data.get("backend") == "cvm" or data.get("profile") == "cvm":
                data.setdefault("resolution", "960x544")
            elif data.get("backend") in ("http", "seedance"):
                data.setdefault("resolution", "720p")
        return data

    @property
    def official(self):
        return self.backend in ("minimax", "seedance")

    def check_options(self):
        if not self.official:
            return
        if self.profile != "general" or self.endpoint:
            raise ValueError(
                "Official video services use fixed API routes and the general profile."
            )
        from .models.video.official import provider

        provider(self).check(self)

    @property
    def uses_cvm(self):
        return self.backend == "cvm" or self.profile == "cvm"

    def check_inputs(self, duration, ratio, images):
        self.check_options()
        if self.uses_cvm and (
            type(duration) is not int or not 5 <= duration <= 15 or ratio != "16:9" or not images
        ):
            raise ValueError(
                "The CVM backend needs a 5–15 second 16:9 task with a reference image."
            )

    def check(self):
        if self.official:
            self.check_options()
            from .models.video.official import api_key

            api_key(self)
        elif self.backend == "http":
            check_url(self.endpoint, "REELVOLVE_VIDEO_URL")
        else:
            from .models.video.cvm import installation

            installation()


class Limits(Settings):
    max_requests: PositiveInt
    minutes: PositiveInt
    max_total_tokens: PositiveInt | None = None


class Evolution(Settings):
    rounds: PositiveInt = 7
    development_size: PositiveInt = 8
    baseline_repeats: PositiveInt = 2
    development_repeats: PositiveInt = 2
    video_experiments: int = Field(24, ge=0)
    scene_experiments: int = Field(16, ge=0)
    workers: int = Field(2, ge=1, le=32)
    seed: str = "reelvolve"
    research_url: str = ""
    max_searches: int = Field(40, ge=0)
    max_fetches: int = Field(80, ge=0)


class Config(Settings):
    judge: LanguageModel = Field(default_factory=LanguageModel)
    improver: LanguageModel = Field(default_factory=LanguageModel)
    improver_limits: Limits = Field(default_factory=lambda: Limits(max_requests=400, minutes=240))
    evolution: Evolution = Field(default_factory=Evolution)
    llm: LanguageModel = Field(default_factory=LanguageModel)
    video: VideoModel = Field(default_factory=VideoModel)
    scene_limits: Limits = Field(default_factory=lambda: Limits(max_requests=200, minutes=90))
    plan_limits: Limits = Field(default_factory=lambda: Limits(max_requests=32, minutes=15))

    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) if path else {}
            config = cls.model_validate(data)
        except (yaml.YAMLError, ValidationError) as exc:
            raise ValueError(
                f"Invalid configuration in {path}. Check the keys and value types."
            ) from exc
        for role, model in (
            ("LLM", config.llm),
            ("JUDGE", config.judge),
            ("IMPROVER", config.improver),
        ):
            model.base_url = env_value(f"REELVOLVE_{role}_BASE_URL", model.base_url).rstrip("/")
            model.model = env_value(f"REELVOLVE_{role}_MODEL", model.model)
        if config.video.backend == "http":
            config.video.endpoint = env_value("REELVOLVE_VIDEO_URL", config.video.endpoint)
        config.video.check_options()
        return config
