"""Opt-in local handoff of a single canonical Facebook Marketplace item URL."""
from __future__ import annotations

from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import errno
import json
import re
import socket
from threading import Thread
from time import monotonic, sleep

from .marketplace_links import route

HOST = "127.0.0.1"
PORT = 43691
MAX_BODY = 200_000
MAX_TEXT = 60_000
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
PAIRING_KEY = re.compile(r"[A-Za-z0-9_-]{32}")


def valid_origin(origin: str) -> bool:
    return bool(EXTENSION_ORIGIN.fullmatch(origin))


def validate_post(path: str, origin: str, supplied_key: str, key: str, payload: bytes):
    if path not in ("/pair", "/marketplace"):
        return 404, None
    if not valid_origin(origin) or not PAIRING_KEY.fullmatch(supplied_key) or not compare_digest(supplied_key, key):
        return 403, None
    if not 0 < len(payload) <= MAX_BODY:
        return 413, None
    try:
        data = json.loads(payload)
    except (ValueError, UnicodeError):
        return 400, None
    if path == "/pair":
        return (204, None) if data == {} else (400, None)
    if not isinstance(data, dict) or set(data) not in ({"url"}, {"url", "text"}):
        return 400, None
    if not isinstance(data["url"], str) or not isinstance(data.get("text", ""), str) or len(data.get("text", "")) > MAX_TEXT:
        return 400, None
    listing = route(data["url"])
    if not listing or listing[0] != "item":
        return 400, None
    return 204, listing[1]


class LocalOnlyHTTPServer(HTTPServer):
    allow_reuse_address = False
    request_queue_size = 4

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(1.0)
        return sock, address


class BrowserBridge:
    def __init__(self, key, on_listing, *, port=PORT):
        if not PAIRING_KEY.fullmatch(key):
            raise ValueError("Invalid pairing code.")
        self._on_listing = on_listing
        self._recent = (None, 0.0)
        self._last_accepted = 0.0
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass  # Never log URLs, browsing activity or pairing data.

            def _response(self, code, origin=""):
                self.send_response(code)
                if valid_origin(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _request_origin(self):
                if self.headers.get("Host") != f"{HOST}:{self.server.server_port}":
                    return ""
                return self.headers.get("Origin", "")

            def do_OPTIONS(self):
                origin = self._request_origin()
                if not valid_origin(origin) or self.path not in ("/pair", "/marketplace") or self.headers.get("Access-Control-Request-Method") != "POST":
                    return self._response(403)
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CarScout-Key")
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                if self.headers.get("Access-Control-Request-Private-Network") == "true":
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                origin = self._request_origin()
                supplied = self.headers.get("X-CarScout-Key", "")
                if (not valid_origin(origin) or not PAIRING_KEY.fullmatch(supplied)
                        or not compare_digest(supplied, key)):
                    return self._response(403)
                if not bridge._on_listing:
                    return self._response(503, origin)
                if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
                    return self._response(415, origin)
                raw_size = self.headers.get("Content-Length", "")
                if not raw_size.isascii() or not raw_size.isdecimal() or len(raw_size) > 6:
                    return self._response(413, origin)
                size = int(raw_size)
                if not 0 < size <= MAX_BODY:
                    return self._response(413, origin)
                payload = self.rfile.read(size)
                if len(payload) != size:
                    return self._response(400, origin)
                code, url = validate_post(self.path, origin, supplied, key, payload)
                if url:
                    now = monotonic()
                    last_url, last_time = bridge._recent
                    if url == last_url and now - last_time < 2:
                        return self._response(204, origin)
                    if now - bridge._last_accepted < .2:
                        return self._response(429, origin)
                    callback = bridge._on_listing
                    if not callback:
                        return self._response(503, origin)
                    bridge._recent = url, now
                    bridge._last_accepted = now
                    callback(url, json.loads(payload).get("text", ""))
                self._response(code, origin)

        # close() releases the listener on a helper thread. Retry briefly so an
        # immediate re-enable (or a fast app restart) does not fail on a port the
        # previous listener has just released.
        self._server = None
        for attempt in range(6):
            try:
                self._server = LocalOnlyHTTPServer((HOST, port), Handler)
                break
            except OSError as exc:
                if exc.errno not in (errno.EADDRINUSE, 48, 98, 10048) or attempt == 5:
                    raise
                sleep(0.1)
        self.port = self._server.server_port
        self._thread = Thread(target=self._server.serve_forever, args=(.1,),
                              name="CarScoutBrowserBridge", daemon=True)
        self._thread.start()

    def close(self):
        """Revoke delivery immediately; close the listener without blocking Tk."""
        if self._on_listing is None:
            return
        self._on_listing = None
        def stop():
            self._server.shutdown()
            self._server.server_close()
        Thread(target=stop, name="CarScoutBrowserBridgeStop", daemon=True).start()
