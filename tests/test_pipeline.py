"""Run both baseline policies with a scripted tool-calling model and real rendering."""

import json
import re
from pathlib import Path

from reelvolve.config import Config
from reelvolve.data.task import Task
from reelvolve.inference.pipeline import run
from reelvolve.models.llm.client import Client
from reelvolve.models.video import Request
from reelvolve.models.video.cvm import prepare_proxy

ROOT = Path(__file__).resolve().parents[1]

SCENE = """
import * as THREE from '../vendor/three.module.js';
const canvas = document.createElement("canvas");
canvas.width = 960;
canvas.height = 544;
document.body.appendChild(canvas);
const context = canvas.getContext("2d");
window.reconstruction = {
    pause() {},
    seek(t) {
        context.fillStyle = "#eee";
        context.fillRect(0, 0, 960, 544);
        context.fillStyle = "#333";
        context.fillRect(THREE.MathUtils.lerp(0, 920, t / 5), 270, 40, 40);
    },
    getCameraState() {
        return { position: [0, 0, 6], quaternion: [0, 0, 0, 1], fov: 45 };
    }
};
"""


def test_inference_and_h3_conditioning(tmp_path, monkeypatch, reference_image):
    steps = []

    def complete(self, payload):
        tools = {t["function"]["name"] for t in payload["tools"]}
        if "submit" in tools:
            name = "submit"
            args = {
                "text": "Follow [@Video1] with the appearance of [@Image1].",
                "images": [1],
                "use_proxy": True,
            }
        elif not steps:
            workspace = re.search(
                r"Workspace: (.+?)\. Use absolute paths", str(payload["messages"])
            ).group(1)
            name = "file_editor"
            args = {
                "command": "create",
                "path": str(Path(workspace) / "case/main.js"),
                "file_text": SCENE,
            }
        elif len(steps) == 1:
            name, args = "render_video", {}
        else:
            name, args = "deliver", {}
        assert name in tools
        steps.append(name)
        call = {
            "type": "function",
            "id": f"call_{len(steps)}",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        return {
            "id": f"chatcmpl-{len(steps)}",
            "object": "chat.completion",
            "created": 1,
            "model": self.config.model,
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }

    monkeypatch.setattr(Client, "_post", complete)
    config = Config.load(ROOT / "configs/h3.yaml")
    config.llm.base_url = "http://127.0.0.1:8000/v1"
    config.llm.model = "test"
    config.scene_limits.max_requests = 4
    config.plan_limits.max_requests = 1
    task = Task("Move the square to the right.", 5, "16:9", (reference_image,))
    folder = tmp_path / "result"
    summary = run(task, ROOT / "programs/f0", config, folder, stop_after="plan")
    assert steps == ["file_editor", "render_video", "deliver", "submit"]
    assert summary["scene"]["delivery"] == "agent"
    assert summary["scene"]["render"]["determinism"]["ok"]
    assert summary["plan"]["use_proxy"]
    request = Request.load(folder / "request.json")
    assert request.images[0].read_bytes() == task.references[0].read_bytes()
    prepare_proxy(request.proxy, tmp_path / "conditioning.mp4")
    assert not (folder / "final.mp4").exists()
