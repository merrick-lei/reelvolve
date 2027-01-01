"""Adapt a Unix socket to the HTTP interface used by the agent SDK."""

import socketserver
import threading
from http.server import BaseHTTPRequestHandler

import httpx


def connect(address: str) -> str:
    if address.startswith("http://"):
        return address

    class Forwarder(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 128 * 1024 * 1024:
                return self.send_error(413)
            transport = httpx.HTTPTransport(uds=address)
            with httpx.Client(transport=transport, timeout=None, trust_env=False) as client:
                response = client.post(
                    "http://localhost" + self.path,
                    content=self.rfile.read(length),
                    headers={
                        "Authorization": self.headers.get("Authorization", ""),
                        "Content-Type": "application/json",
                    },
                )
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Forwarder)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"
