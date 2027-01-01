"""Submit once, persist the task ID and resume polling across process restarts."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import time
from pathlib import Path

import httpx

from reelvolve.config import VideoModel, env_value

from . import Request, media, minimax, seedance

LOG = logging.getLogger(__name__)
FAILED = {"failed", "expired", "cancelled", "canceled"}
PENDING = {"queued", "running"}
TRANSIENT = {408, 429, 500, 502, 503, 504}


def provider(config: VideoModel):
    return {"minimax": minimax, "seedance": seedance}[config.backend]


def api_key(config: VideoModel) -> str:
    variable = provider(config).KEY_ENV
    value = env_value(variable)
    if not value:
        raise ValueError(f"Set {variable} to use the {config.backend} video backend.")
    return value


def _client():
    return httpx.Client(trust_env=False, follow_redirects=False)


def _identifier(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value):
        raise RuntimeError(
            "Expected a valid provider ID. Check the provider console before submitting again."
        )
    return value


class Receipt:
    """Keep the request identity and IDs, never the API key or media URLs."""

    def __init__(self, stream, identity, config):
        self.stream = stream
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another process is handling this output.") from None
        raw = stream.read()
        if raw:
            self.data = json.loads(raw)
            if not isinstance(self.data, dict) or not isinstance(self.data.get("status"), str):
                raise ValueError(
                    "Invalid video task receipt. Check the provider console before proceeding."
                )
            if self.data.get("request_sha256") != identity:
                raise ValueError("This task belongs to a different request. Choose another output.")
        else:
            self.data = {
                "backend": config.backend,
                "model": config.model,
                "request_sha256": identity,
                "status": "prepared",
            }

    def update(self, **changes):
        self.data.update(changes)
        self.stream.seek(0)
        self.stream.write(json.dumps(self.data, indent=2) + "\n")
        self.stream.truncate()
        self.stream.flush()
        os.fsync(self.stream.fileno())


class API:
    def __init__(self, config, client):
        self.provider = provider(config)
        self.origin = self.provider.origin(config)
        self.key = api_key(config)
        self.client = client
        self.interval = config.poll_interval_seconds
        self.deadline = time.monotonic() + config.timeout_seconds

    def remaining(self):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise RuntimeError(
                "Polling deadline reached. Resume with generate and the same output path."
            )
        return seconds

    def wait(self, seconds=None):
        time.sleep(min(seconds or self.interval, self.remaining()))

    @staticmethod
    def identifier(data, key):
        return _identifier(data.get(key))

    def post(self, path, **kwargs):
        return self._json("POST", path, **kwargs)

    def get(self, path):
        return self._json("GET", path)

    def _json(self, method, path, **kwargs):
        headers = {"Authorization": f"Bearer {self.key}"}
        if "content" in kwargs:
            headers["Content-Type"] = "application/json"
        for attempt in range(4):
            try:
                response = self.client.request(
                    method,
                    self.origin + path,
                    headers=headers,
                    timeout=min(self.remaining(), 120),
                    **kwargs,
                )
            except httpx.HTTPError:
                if method == "GET" and attempt < 3:
                    self.wait(2**attempt)
                    continue
                raise RuntimeError(f"Provider {method} failed. No POST was retried.") from None
            if method == "GET" and response.status_code in TRANSIENT and attempt < 3:
                self.wait(2**attempt)
                continue
            if not response.is_success:
                raise RuntimeError(f"Provider {method} returned HTTP {response.status_code}.")
            try:
                body = response.json()
            except ValueError:
                raise RuntimeError("Provider returned an invalid JSON response.") from None
            if not isinstance(body, dict) or body.get("error") and not body.get("status"):
                raise RuntimeError("The provider returned an API error.")
            return body
        raise RuntimeError("Provider unavailable.")

    def poll(self, receipt: Receipt) -> str:
        task_id = self.identifier(receipt.data, "task_id")
        while True:
            task = self.provider.task(self.get(self.provider.QUERY + task_id))
            if not isinstance(task, dict) or task.get("id") != task_id:
                raise RuntimeError("Mismatched video task ID.")
            state = task.get("status")
            if not isinstance(state, str) or state not in PENDING | FAILED | {"succeeded"}:
                raise RuntimeError("The provider returned an unknown task status.")
            if receipt.data["status"] != state:
                receipt.update(status=state)
                LOG.info("Video task %s is %s", task_id, state)
            if state in FAILED:
                raise RuntimeError(f"Video task {task_id} ended with status {state}.")
            if state == "succeeded":
                content = task.get("content")
                url = content.get(self.provider.URL_FIELD) if isinstance(content, dict) else None
                if not media.is_https(url):
                    raise RuntimeError("The completed task is missing a secure video URL.")
                return url
            self.wait()


def _download(url: str, output: Path, timeout: float):
    """Fetch a signed result on a separate connection without provider credentials."""
    try:
        with _client() as client:
            for _ in range(4):
                if not media.is_https(url):
                    raise RuntimeError("Expected an HTTPS download URL.")
                with client.stream("GET", url, timeout=timeout) as response:
                    if response.has_redirect_location:
                        url = str(response.url.join(response.headers["location"]))
                        continue
                    if response.status_code != 200:
                        raise RuntimeError(f"Video download returned HTTP {response.status_code}.")
                    with output.open("xb") as out:
                        for chunk in response.iter_bytes():
                            out.write(chunk)
                    return
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise RuntimeError(
            "Video download failed. Resume with generate and the same output path."
        ) from None
    raise RuntimeError("Too many redirects during video download.")


def render(request: Request, config: VideoModel, output: Path, record: Path):
    identity = media.fingerprint(request, config)
    with open(
        record,
        "r+",
        encoding="utf8",
        opener=lambda p, flags: os.open(p, flags | os.O_CREAT | os.O_NOFOLLOW, 0o600),
    ) as stream:
        stream.seek(0)
        receipt = Receipt(stream, identity, config)
        state = receipt.data["status"]
        if state in FAILED:
            raise RuntimeError(
                f"The previous task {_identifier(receipt.data.get('task_id'))} ended with status {state}."
            )
        if "task_id" not in receipt.data:
            if state not in {"prepared", "processing_file"}:
                raise RuntimeError(
                    "The previous submission has no confirmed ID. Check the provider console before trying another output."
                )
            body = media.prepare(request, config)
        with _client() as client:
            api = API(config, client)
            if "task_id" not in receipt.data:
                if api.provider is seedance and isinstance(request.proxy, Path):
                    if "file_id" not in receipt.data:
                        receipt.update(status="uploading")
                    url = seedance.upload_proxy(api, request.proxy, receipt)
                    body["content"][-1]["video_url"]["url"] = url
                encoded = media.encode(body)
                api.remaining()
                receipt.update(status="submitting")
                try:
                    result = api.post(api.provider.CREATE, content=encoded)
                    task_id = api.identifier(result, api.provider.ID_FIELD)
                except RuntimeError as exc:
                    raise RuntimeError(
                        f"{exc} No video task ID confirmed. Check the provider console before resubmitting."
                    ) from None
                receipt.update(status="submitted", task_id=task_id)
                LOG.info("Submitted video task %s. Saved %s", task_id, record.name)
            url = api.poll(receipt)
        _download(url, output, api.remaining())
    return receipt.data["task_id"]
