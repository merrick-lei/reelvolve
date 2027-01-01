"""A non-streaming OpenAI-compatible client with a per-stage request budget."""

from __future__ import annotations

from threading import Lock

import httpx

from reelvolve.config import LanguageModel, Limits, env_value


def _group_tool_output(items: list[dict]) -> list[dict]:
    """Send text and frames from one tool invocation under a single call ID."""
    grouped = []
    by_call = {}
    for item in items:
        if item.get("type") != "function_call_output":
            grouped.append(item)
            continue
        key = item["call_id"]
        if key not in by_call:
            by_call[key] = dict(item)
            grouped.append(by_call[key])
            continue
        parts = []
        for value in (by_call[key]["output"], item["output"]):
            if isinstance(value, str):
                parts.append({"type": "input_text", "text": value})
            else:
                parts.extend(value)
        by_call[key]["output"] = parts
    return grouped


class ModelError(RuntimeError):
    """A request could not be completed. Provider response bodies stay private."""


class Client:
    def __init__(self, config: LanguageModel, limits: Limits, *, role: str = "LLM"):
        self.key_env = f"REELVOLVE_{role}_API_KEY"
        self.config = config
        self.limits = limits
        self.requests = self.context_tokens = self.total_tokens = 0
        self.truncation = {}
        self.error = None
        self._lock = Lock()

    @property
    def context_limit(self):
        return self.config.context_limit

    @property
    def exhausted(self):
        budget = self.limits.max_total_tokens
        return self.requests >= self.limits.max_requests or (
            budget is not None and self.total_tokens >= budget
        )

    def summary(self):
        return {
            "requests": self.requests,
            "max_requests": self.limits.max_requests,
            "total_tokens": self.total_tokens,
            "max_total_tokens": self.limits.max_total_tokens,
        }

    def complete(self, payload: dict) -> dict:
        with self._lock:
            if self.error:
                raise ModelError(self.error)
            if self.exhausted:
                raise ModelError("Stage request limit reached.")
            self.requests += 1
            try:
                result = self._post(payload)
                usage = result.get("usage") or {}
                self.context_tokens = int(
                    usage.get("input_tokens") or usage.get("prompt_tokens") or 0
                )
                self.total_tokens += int(
                    usage.get("total_tokens")
                    or (
                        self.context_tokens
                        + int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                    )
                )
                if self.limits.max_total_tokens and not (
                    usage.get("total_tokens") or self.context_tokens
                ):
                    raise ModelError(
                        "This endpoint did not report token usage. Token budgeting requires usage data."
                    )
                reason = (result.get("incomplete_details") or {}).get("reason")
                if result.get("choices"):
                    reason = result["choices"][0].get("finish_reason")
                self.truncation = {
                    "last_call_key": str(self.requests),
                    "last_truncated": reason in {"length", "max_output_tokens"},
                    "last_truncation_reason": reason,
                }
                return result
            except ModelError as exc:
                self.error = str(exc)
                raise
            except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
                self.error = f"Language model request failed ({type(exc).__name__}). Check the URL, model and protocol."
                raise ModelError(self.error) from None

    def _post(self, payload: dict) -> dict:
        config = self.config
        responses = config.protocol == "responses"
        key = env_value(self.key_env)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        payload = dict(payload, model=config.model, stream=False)
        for field in (
            "stream_options",
            "prompt_cache_key",
            "reasoning_effort",
            "reasoning",
            "prompt_cache_retention",
        ):
            payload.pop(field, None)
        token_key = (
            "max_output_tokens"
            if responses
            else ("max_completion_tokens" if "max_completion_tokens" in payload else "max_tokens")
        )
        for option in ("max_tokens", "max_output_tokens", "max_completion_tokens"):
            payload.pop(option, None)
        payload[token_key] = config.max_output_tokens
        if responses:
            payload["store"] = False
            if isinstance(payload.get("input"), list):
                payload["input"] = _group_tool_output(payload["input"])
            if config.reasoning_effort:
                payload["reasoning"] = {"effort": config.reasoning_effort}
        elif config.reasoning_effort:
            payload["reasoning_effort"] = config.reasoning_effort

        response = httpx.post(
            config.base_url + config.path,
            json=payload,
            headers=headers,
            timeout=config.timeout_seconds,
            trust_env=False,
        )
        if not response.is_success:
            raise ModelError(
                f"Language model returned HTTP {response.status_code}. Check credentials, model, input size and protocol."
            )
        result = response.json()
        if (
            not isinstance(result, dict)
            or result.get("error")
            or not result.get("output" if responses else "choices")
        ):
            raise ModelError(
                "Expected a non-streaming model response containing a message or tool call."
            )
        return result
