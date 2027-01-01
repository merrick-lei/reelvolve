"""Run four independent video judgments or recompute scores from a saved bundle."""

from __future__ import annotations

import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from ..config import LanguageModel, Limits
from ..data.dataset import Example
from ..models.llm.client import Client
from ..runtime.workspace import write_json
from . import encoding, video_inputs
from .aggregation import score_observations
from .config import PROMPTS
from .media import Image, sample_points


def check_model(model: LanguageModel):
    if model.protocol != "chat_completions":
        raise ValueError("The judge requires Chat Completions with inline video_url support.")
    model.check("JUDGE")


def _message_part(part):
    if isinstance(part, str):
        return {"type": "text", "text": part}
    if isinstance(part, Image):
        content, mime, key = part.jpeg, "image/jpeg", "image_url"
    else:
        content, mime, key = part.path.read_bytes(), "video/mp4", "video_url"
    url = f"data:{mime};base64," + base64.b64encode(content).decode("ascii")
    return {"type": key, key: {"url": url}}


def _run_judge(key, job, model):
    system, messages, expected, validate = job
    chat = [{"role": "system", "content": system}]
    for message in messages:
        chat.append(
            {"role": message["role"], "content": [_message_part(p) for p in message["content"]]}
        )
    client = Client(model, Limits(max_requests=2, minutes=20), role="JUDGE")
    for attempt in range(2):
        result = client.complete({"messages": chat})
        text = result["choices"][0]["message"].get("content") or ""
        try:
            response = json.loads(
                text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            )
            errors = validate(response, expected)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            errors = ["Provide a single JSON object conforming to the requested schema."]
        if not errors:
            return {"response": response, "usage": client.summary()}
        if not attempt:
            chat.extend(
                [
                    {"role": "assistant", "content": text},
                    {
                        "role": "user",
                        "content": "Correct the response and return JSON only. "
                        + " | ".join(errors[:6]),
                    },
                ]
            )
    raise ValueError(f"Invalid judgment {key} after correction. " + " | ".join(errors[:4]))


def score_bundle(example: Example, bundle: dict):
    if bundle["task_sha256"] != example.fingerprint():
        raise ValueError("The responses belong to a different task or rubric.")
    return score_observations(
        example.rubric, bundle["observations"], bundle["anchors"], bundle["has_proxy"]
    )


def evaluate(
    example: Example,
    final: Path,
    proxy: Path | None,
    model: LanguageModel,
    output: Path | None,
    *,
    check=False,
):
    """Validate and score the delivered video. A successful channel can be reused on resume."""
    if not check:
        check_model(model)
        if output is None:
            raise ValueError("Evaluation requires an output folder.")
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="judging-") as work:
        folder = Path(work)
        normal = encoding.prepare_video(final, folder)
        slow = encoding.prepare_slowdown_video(final, folder)
        comparison = encoding.prepare_slowdown_video(proxy, folder) if proxy else None
        jobs = video_inputs.prepare(example.task, example.rubric, normal, slow, comparison)
        for system, messages, _, _ in jobs.values():
            encoding.preflight(system, messages)
        anchors = [label for label, _, _ in sample_points(normal.frames, normal.fps)]
        meta = {
            "task_sha256": example.fingerprint(),
            "anchors": anchors,
            "has_proxy": proxy is not None,
            "media": [v.sha256 for v in [normal, slow, comparison] if v],
            "prompts": {
                p.stem: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(PROMPTS.glob("*.md"))
            },
            "model": model.model,
            "settings_sha256": hashlib.sha256(model.model_dump_json().encode()).hexdigest(),
        }
        if check:
            return {"channels": list(jobs), "anchors": anchors, "has_proxy": proxy is not None}
        identity = output / "inputs.json"
        if identity.exists() and json.loads(identity.read_text()) != meta:
            raise ValueError("Evaluation inputs or model changed. Choose a new output.")
        write_json(identity, meta)

        def channel(key):
            target = output / f"{key}.json"
            if target.is_file():
                return json.loads(target.read_text())
            data = _run_judge(key, jobs[key], model)
            write_json(target, data)
            return data

        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            results = dict(zip(jobs, pool.map(channel, jobs), strict=True))
        bundle = {**meta, "observations": {k: v["response"] for k, v in results.items()}}
        scores = score_bundle(example, bundle)
        if not scores["complete"]:
            raise ValueError("One or more metrics are missing. Inspect the judge responses.")
        scores["usage"] = {k: v["usage"] for k, v in results.items()}
        write_json(output / "responses.json", bundle)
        write_json(output / "scores.json", scores)
        return scores


def inputs(folder: Path):
    """Use the proxy only if it was actually selected for video generation."""
    request = folder / "request.json"
    proxy = json.loads(request.read_text()).get("proxy") if request.is_file() else None
    return folder / "final.mp4", folder / "proxy.mp4" if proxy == "proxy.mp4" else None
