"""Serve CodeVideoModel on the loopback interface of a GPU host."""

from __future__ import annotations

import argparse
import json
import secrets
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.requests import Request as HTTPRequest
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from reelvolve.config import VideoModel, env_value

from . import Request, cvm
from .http import GPU_BUSY_MESSAGE


def create_app(token: str, timeout_seconds: int = 3600):
    if not token:
        raise ValueError("Set REELVOLVE_VIDEO_API_KEY on both client and server.")
    limits = VideoModel(backend="cvm", timeout_seconds=timeout_seconds)
    busy = Lock()

    async def generate(request: HTTPRequest):
        auth = request.headers.get("authorization", "")
        if not secrets.compare_digest(auth.encode(), f"Bearer {token}".encode()):
            return PlainTextResponse("Authentication required", status_code=401)
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= 128 * 1024 * 1024:
            return PlainTextResponse(
                "Send a body up to 128 MiB with Content-Length.", status_code=413
            )
        if not busy.acquire(blocking=False):
            return PlainTextResponse(GPU_BUSY_MESSAGE, status_code=409)
        try:
            with TemporaryDirectory(prefix="h3-request-") as tmp:
                root = Path(tmp)
                try:
                    async with request.form(max_files=2, max_fields=1, max_part_size=64000) as form:
                        metadata = json.loads(form["request"])
                        if (
                            metadata["image_count"] != 1
                            or metadata["use_proxy"] is not True
                            or metadata["model"] != "MiniMax-H3"
                        ):
                            raise ValueError
                        duration = metadata["duration_seconds"]
                        ratio = metadata["aspect_ratio"]
                        limits.check_inputs(duration, ratio, [form["image"]])
                        proxy, image = root / "proxy.mp4", root / "reference.png"
                        for field, path in (("proxy", proxy), ("image", image)):
                            part = form[field]
                            if not isinstance(part, UploadFile):
                                raise TypeError
                            with path.open("xb") as f:
                                while chunk := await part.read(1024 * 1024):
                                    f.write(chunk)
                        plan = Request(metadata["prompt"], duration, ratio, proxy, (image,))
                        plan.check()
                        await run_in_threadpool(cvm.check_proxy, proxy, duration)
                except (KeyError, ValueError, TypeError, OSError):
                    return PlainTextResponse(
                        "Expected one image and a matching 5–15 second 16:9 proxy.", status_code=422
                    )
                output = root / "video.mp4"
                try:
                    await run_in_threadpool(cvm.render, plan, limits, output)
                    return Response(output.read_bytes(), media_type="video/mp4")
                except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                    return PlainTextResponse("H3 generation failed.", status_code=500)
        finally:
            busy.release()

    return Starlette(routes=[Route("/generate", generate, methods=["POST"])])


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args()
    cvm.installation()
    app = create_app(env_value("REELVOLVE_VIDEO_API_KEY"), args.timeout)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
