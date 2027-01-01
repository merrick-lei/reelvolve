"""Expose only stage tools and the selected model to the isolated agent."""

from __future__ import annotations

import json
import secrets
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import ThreadingUnixStreamServer
from threading import Thread

from reelvolve.models.llm.client import ModelError

MAX_BODY = 128 * 1024 * 1024


@contextmanager
def controller(session, folder: Path):
    token = secrets.token_urlsafe(32)
    client = session.gateway

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, data):
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not secrets.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}"):
                return self.reply(403, {"error": "Invalid stage token."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= MAX_BODY:
                    return self.reply(413, {"error": "Request exceeds the stage limit."})
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise TypeError
            except (ValueError, TypeError, UnicodeError):
                return self.reply(400, {"error": "Invalid JSON body."})
            try:
                if self.path.startswith("/rpc/"):
                    return self.reply(200, session.call(self.path[5:], payload))
                if self.path != "/v1" + client.config.path:
                    return self.reply(404, {"error": "Unknown stage route."})
                if session.stage_status()["ended"]:
                    return self.reply(429, {"error": {"message": "Stage has ended."}})
                return self.reply(200, client.complete(payload))
            except ModelError as exc:
                return self.reply(502, {"error": {"message": str(exc)}})
            except (BrokenPipeError, ConnectionResetError):
                return
            except (OSError, ValueError, TypeError, RuntimeError, KeyError) as exc:
                return self.reply(500, {"error": f"Stage error ({type(exc).__name__})."})

    if sys.platform == "linux":
        address = str(folder / "controller.sock")
        server = ThreadingUnixStreamServer(address, Handler)
        server.daemon_threads = True
    else:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        address = f"http://127.0.0.1:{server.server_port}"
    with server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield address, token
        finally:
            server.shutdown()
            thread.join()
