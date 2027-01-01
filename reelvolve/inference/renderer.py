"""Render seekable Three.js scenes and verify camera paths and frame determinism.

Adapted from CodeVideoModel's renderer. Reelvolve snapshots scene sources,
checks repeated seeks and records a camera trajectory for each draft.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageOps

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
SERVED = ("case", "lib", "vendor")
SUFFIXES = {".html", ".js", ".mjs", ".css", ".json", ".glsl", ".wgsl"}
SNAPSHOT_LIMIT = 20_000_000
LOAD_TIMEOUT_MS = 60_000
READY_TIMEOUT_MS = 20_000
SEEK_TIMEOUT_MS = 30_000
FFMPEG_WAIT = 120
DEFAULT_RENDER_SLOTS = 5


def _initial_render_slots() -> int:
    raw = os.environ.get("REELVOLVE_RENDER_SLOTS", "").strip()
    if raw:
        try:
            n = int(raw)
            if n >= 1:
                return n
        except ValueError:
            pass
    return DEFAULT_RENDER_SLOTS


_RENDER_SLOTS_LOCK = threading.Lock()
_RENDER_SLOTS_LIMIT = _initial_render_slots()
_RENDER_SEM = threading.BoundedSemaphore(_RENDER_SLOTS_LIMIT)


def get_render_slots() -> int:
    return _RENDER_SLOTS_LIMIT


def set_render_slots(n: int) -> int:
    """Reconfigure local Playwright/Three.js render concurrency semaphore (for tests/runtime tuning)."""
    global _RENDER_SLOTS_LIMIT, _RENDER_SEM
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError("render slots must be a positive integer")
    with _RENDER_SLOTS_LOCK:
        _RENDER_SLOTS_LIMIT = n
        _RENDER_SEM = threading.BoundedSemaphore(n)
    return n


@contextmanager
def render_slot():
    """Bound concurrent local Chromium/SwiftShader renders to control memory use."""
    sem = _RENDER_SEM
    sem.acquire()
    try:
        yield
    finally:
        sem.release()


class RenderError(RuntimeError):
    """The scene violates the contract or failed to render; the message is shown to the agent."""


@dataclass
class Snapshot:
    path: Path
    sha256: str
    files: list[str] = field(default_factory=list)


def tree_hash(root: Path, dirs=SERVED) -> tuple[str, list[str]]:
    h = hashlib.sha256()
    files = []
    for d in dirs:
        base = root / d
        if base.is_symlink():
            raise RenderError("Scene directories cannot be symbolic links.")
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_symlink() or not p.resolve().is_relative_to(root.resolve()):
                raise RenderError("Scene files cannot be symbolic links.")
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                if rel.startswith("case/") and p.suffix.lower() not in SUFFIXES:
                    continue
                files.append(rel)
                h.update(rel.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest(), files


def snapshot(work: Path, store: Path) -> Snapshot:
    """Copy the served source of the workspace into store/<sha>/; identical sources share one copy."""
    sha, files = tree_hash(work)
    total = sum((work / f).stat().st_size for f in files)
    if total > SNAPSHOT_LIMIT:
        raise RenderError(f"source is {total} bytes; the limit is {SNAPSHOT_LIMIT}")
    if "case/index.html" not in files:
        raise RenderError("case/index.html is missing")
    dest = store / sha[:24]
    if not dest.is_dir():
        tmp = store / (sha[:24] + ".tmp-" + secrets.token_hex(4))
        for rel in files:
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(work / rel, target)
        tmp.replace(dest)
    return Snapshot(dest, sha, files)


def check_times(times, frames: int, fps: int) -> list[float]:
    end = (frames - 1) / fps
    out = []
    for t in times:
        if (
            isinstance(t, bool)
            or not isinstance(t, (int, float))
            or not math.isfinite(t)
            or not 0 <= t <= end + 1e-9
        ):
            raise RenderError(f"time {t!r} is outside the video (0 – {end:.4f} s)")
        out.append(float(min(t, end)))
    return out


def frame_of(t: float, fps: int, frames: int) -> int:
    return max(0, min(frames - 1, round(t * fps)))


def probe_times(sha: str, frames: int, fps: int) -> tuple[float, float]:
    """Two distinct interior frame times chosen from the snapshot hash."""
    if frames < 4:
        return 0.0, (frames - 1) / fps
    n = int(sha[:16], 16)
    a = 1 + n % (frames - 2)
    b = 1 + (n // (frames - 2)) % (frames - 2)
    if b == a:
        b = 1 + (a + (frames - 2) // 2) % (frames - 2)
    return a / fps, b / fps


class _Server:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.token = secrets.token_urlsafe(24)
        root_, token = self.root, self.token

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                name = unquote(urlsplit(self.path).path).lstrip("/") or "case/index.html"
                path = (root_ / name).resolve()
                allowed = any(path.is_relative_to(root_ / d) for d in SERVED)
                if (
                    self.headers.get("X-Render-Token") != token
                    or not allowed
                    or path.suffix not in SUFFIXES
                ):
                    self.send_error(403)
                    return
                if not path.is_file():
                    self.send_error(404)
                    return
                body = path.read_bytes()
                self.send_response(200)
                ctype = (
                    "text/javascript"
                    if path.suffix in {".js", ".mjs"}
                    else mimetypes.guess_type(name)[0]
                )
                self.send_header("Content-Type", ctype or "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"


class _Page:
    """One loaded scene in headless Chromium (software WebGL)."""

    def __init__(self, snap: Snapshot, settings: dict):
        self.snap, self.settings = snap, settings
        self.errors: list[str] = []
        self.console: list[str] = []
        self.missing: list[str] = []
        self.blocked: list[str] = []

    def __enter__(self):
        from playwright.sync_api import Error as BrowserError
        from playwright.sync_api import sync_playwright

        w, h = self.settings["width"], self.settings["height"]
        self._srv = _Server(self.snap.path).__enter__()
        self._pw = sync_playwright().start()
        try:
            self.browser = self._pw.chromium.launch(
                args=[
                    "--disable-dev-shm-usage",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-unsafe-swiftshader",
                ]
            )
            page = self.browser.new_page(
                viewport={"width": w, "height": h},
                device_scale_factor=1,
                service_workers="block",
                extra_http_headers={"X-Render-Token": self._srv.token},
            )
            origin = self._srv.origin

            def route(r):
                if r.request.url.startswith(origin + "/"):
                    r.continue_()
                else:
                    self.blocked.append(r.request.url[:200])
                    r.abort()

            page.context.route("**/*", route)
            page.context.route_web_socket("**/*", lambda ws: ws.close())
            page.on("pageerror", lambda e: self.errors.append(str(e)[:1000]))
            page.on(
                "response",
                lambda r: (
                    self.missing.append(f"{r.status} {r.url.replace(origin, '')}")
                    if r.status >= 400 and len(self.missing) < 20
                    else None
                ),
            )
            page.on(
                "console",
                lambda m: (
                    self.console.append(m.text[:300])
                    if m.type == "error" and len(self.console) < 20
                    else None
                ),
            )
            page.set_default_timeout(SEEK_TIMEOUT_MS)
            page.goto(
                origin + "/case/index.html", wait_until="networkidle", timeout=LOAD_TIMEOUT_MS
            )
            self._raise_errors("loading the page")
            try:
                page.wait_for_function(
                    "() => typeof window.reconstruction?.seek === 'function' && "
                    "typeof window.reconstruction?.pause === 'function'",
                    timeout=READY_TIMEOUT_MS,
                )
            except BrowserError:
                self._raise_errors("waiting for window.reconstruction")
                detail = {"failed_requests": self.missing, "console_errors": self.console[:5]}
                raise RenderError(
                    f"window.reconstruction.seek / pause did not appear within {READY_TIMEOUT_MS // 1000} s; "
                    + json.dumps(detail, ensure_ascii=False)
                ) from None
            page.evaluate("window.reconstruction.pause()")
            self.canvas = page.locator("canvas")
            if self.canvas.count() != 1:
                raise RenderError(
                    f"the page must have exactly one canvas; found {self.canvas.count()}"
                )
            self.page = page
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        try:
            if getattr(self, "browser", None):
                self.browser.close()
        finally:
            try:
                self._pw.stop()
            finally:
                self._srv.__exit__(None, None, None)

    def _raise_errors(self, during: str) -> None:
        if self.errors:
            msg = "; ".join(dict.fromkeys(self.errors))[:3000]
            raise RenderError(f"page error while {during}: {msg}")

    def capture(self, t: float) -> bytes:
        try:
            self.page.evaluate("async t => { await window.reconstruction.seek(t); }", t)
        except Exception as e:  # noqa: BLE001
            self._raise_errors(f"seek({t:.4f})")
            raise RenderError(f"seek({t:.4f}) failed: {str(e)[:500]}") from None
        self._raise_errors(f"seek({t:.4f})")
        raw = self.canvas.screenshot()
        with Image.open(io.BytesIO(raw)) as im:
            if im.size != (self.settings["width"], self.settings["height"]):
                raise RenderError(
                    f"canvas is {im.size[0]}×{im.size[1]}; the spec is "
                    f"{self.settings['width']}×{self.settings['height']}"
                )
        return raw

    def camera(self, frame: int) -> dict:
        if not self.page.evaluate("typeof window.reconstruction.getCameraState === 'function'"):
            raise RenderError("window.reconstruction.getCameraState() is missing")
        state = self.page.evaluate("window.reconstruction.getCameraState()") or {}
        for key, n in (("position", 3), ("quaternion", 4)):
            v = state.get(key)
            if (
                not isinstance(v, list)
                or len(v) != n
                or any(
                    isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
                    for x in v
                )
            ):
                raise RenderError(f"invalid camera {key} at frame {frame}: {str(v)[:120]}")
        fov = state.get("fov")
        if isinstance(fov, bool) or not isinstance(fov, (int, float)) or not 0 < fov < 180:
            raise RenderError(f"invalid camera fov at frame {frame}: {fov!r}")
        return {"position": state["position"], "quaternion": state["quaternion"], "fov": fov}

    def determinism(self) -> dict:
        s = self.settings
        end = (s["frames"] - 1) / s["fps"]
        a, b = probe_times(self.snap.sha256, s["frames"], s["fps"])
        order = [0.0, a, end, b, a, 0.0, b]
        shots = [hashlib.sha256(self.capture(t)).hexdigest() for t in order]
        pairs = {
            "0": (shots[0], shots[5]),
            f"{a:.4f}": (shots[1], shots[4]),
            f"{b:.4f}": (shots[3], shots[6]),
        }
        bad = [t for t, (x, y) in pairs.items() if x != y]
        if bad:
            raise RenderError(
                "seek() is not deterministic: revisiting t = "
                + ", ".join(bad)
                + " s in the order "
                + " → ".join(f"{t:.3f}" for t in order)
                + " gave different pixels. "
                "Derive the state only from t and seed any randomness."
            )
        return {"order": order, "ok": True}


def render_frames(
    snap: Snapshot, settings: dict, times: list[float], *, check_determinism: bool = True
) -> tuple[list[bytes], dict]:
    times = check_times(times, settings["frames"], settings["fps"])
    with render_slot(), _Page(snap, settings) as page:
        det = (
            page.determinism()
            if check_determinism
            else {"skipped": "already verified for this snapshot"}
        )
        pngs = [page.capture(t) for t in times]
        cams = [page.camera(frame_of(t, settings["fps"], settings["frames"])) for t in times[:1]]
        info = {
            "determinism": det,
            "blocked_requests": page.blocked[:20],
            "console_errors": page.console[:10],
            "camera_at_first_time": cams[0] if cams else None,
        }
    return pngs, info


def video_info(path: Path) -> dict:
    r = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    text = r.stderr
    video = re.search(
        r"Stream #\S+.*?Video: (\w+).*?, (\w+)(?:\([^)]*\))?, (\d+)x(\d+).*?([\d.]+) fps", text
    )
    nframes, _secs = imageio_ffmpeg.count_frames_and_secs(str(path))
    return {
        "codec": video.group(1) if video else None,
        "pix_fmt": video.group(2) if video else None,
        "width": int(video.group(3)) if video else None,
        "height": int(video.group(4)) if video else None,
        "fps": float(video.group(5)) if video else None,
        "audio": "Audio:" in text,
        "frames": nframes,
    }


def check_video(path: Path, settings: dict) -> dict:
    info = video_info(path)
    want = {
        "codec": "h264",
        "pix_fmt": "yuv420p",
        "width": settings["width"],
        "height": settings["height"],
        "fps": float(settings["fps"]),
        "audio": False,
        "frames": settings["frames"],
    }
    bad = {k: (info.get(k), v) for k, v in want.items() if info.get(k) != v}
    if bad:
        raise RenderError(f"encoded video does not match the spec: {bad}")
    return info


def render_video(snap: Snapshot, settings: dict, out_dir: Path) -> dict:
    """Render every frame, encode proxy.mp4 and camera_trajectory.json into out_dir (atomic)."""
    w, h, fps, count = settings["width"], settings["height"], settings["fps"], settings["frames"]
    out_dir.mkdir(parents=True, exist_ok=True)
    partial = out_dir / "proxy.partial.mp4"
    trajectory = []
    with render_slot(), _Page(snap, settings) as page:
        det = page.determinism()
        proc = subprocess.Popen(
            [
                FFMPEG,
                "-v",
                "error",
                "-y",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-framerate",
                str(fps),
                "-i",
                "pipe:0",
                "-an",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-threads",
                "1",
                str(partial),
            ],
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            for i in range(count):
                proc.stdin.write(page.capture(i / fps))
                trajectory.append({"frame": i, "time": i / fps, **page.camera(i)})
            proc.stdin.close()
            if proc.wait(timeout=FFMPEG_WAIT) != 0:
                raise RenderError(
                    "FFmpeg failed: " + proc.stderr.read().decode(errors="replace")[-500:]
                )
        finally:
            if proc.stdin and not proc.stdin.closed:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
            if proc.stderr:
                proc.stderr.close()
        blocked = page.blocked[:20]
    info = check_video(partial, settings)
    camera = {"width": w, "height": h, "fps": fps, "frames": count, "trajectory": trajectory}
    (out_dir / "camera_trajectory.json").write_text(json.dumps(camera, indent=1), encoding="utf-8")
    partial.replace(out_dir / "proxy.mp4")
    sha = hashlib.sha256((out_dir / "proxy.mp4").read_bytes()).hexdigest()
    meta = {
        "snapshot_sha256": snap.sha256,
        "proxy_sha256": sha,
        "video": info,
        "determinism": det,
        "blocked_requests": blocked,
    }
    (out_dir / "render.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


def video_frames(video: Path, indices: list[int]) -> list[bytes]:
    out = []
    for i in indices:
        r = subprocess.run(
            [
                FFMPEG,
                "-v",
                "error",
                "-i",
                str(video),
                "-vf",
                f"select=eq(n\\,{int(i)})",
                "-frames:v",
                "1",
                "-fps_mode",
                "passthrough",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            check=False,
            capture_output=True,
            timeout=120,
        )
        if r.returncode != 0 or not r.stdout:
            raise RenderError(f"could not read frame {i} of the video")
        out.append(r.stdout)
    return out


def crop_image(raw: bytes, crop: dict | None) -> Image.Image:
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if crop:
        if not isinstance(crop, dict):
            raise RenderError("Expected a crop object.")
        x, y, cw, ch = (float(crop.get(k, d)) for k, d in (("x", 0), ("y", 0), ("w", 1), ("h", 1)))
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < cw <= 1 - x + 1e-9 and 0 < ch <= 1 - y + 1e-9):
            raise RenderError(
                "crop must be {x, y, w, h} as fractions of the frame, inside the frame"
            )
        W, H = im.size
        im = im.crop((round(x * W), round(y * H), round((x + cw) * W), round((y + ch) * H)))
    return im


def contact_sheet(
    frames: list[bytes], labels: list[str], crop: dict | None = None, cols: int | None = None
) -> bytes:
    """One JPEG for the agent. One or two frames are returned at full size, more as a labelled grid."""
    images = [crop_image(f, crop) for f in frames]
    n = len(images)
    if n <= 2:
        cell_w = min(1280, max(im.width for im in images)) if crop is None else 960
    else:
        cell_w = 400
    cols = cols or (n if n <= 2 else 4 if n > 6 else 3)
    rows = math.ceil(n / cols)
    ar = images[0].height / images[0].width
    cell_h = round(cell_w * ar)
    sheet = Image.new("RGB", (cols * cell_w, rows * (cell_h + 20)), "white")
    draw = ImageDraw.Draw(sheet)
    for k, (im, lab) in enumerate(zip(images, labels)):
        r, c = divmod(k, cols)
        thumb = ImageOps.contain(im, (cell_w, cell_h))
        sheet.paste(thumb, (c * cell_w + (cell_w - thumb.width) // 2, r * (cell_h + 20) + 20))
        draw.text((c * cell_w + 6, r * (cell_h + 20) + 4), lab, fill="black")
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=85)
    return buf.getvalue()
