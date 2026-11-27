"""A tiny local website with forms, for the benchmark's form-filling tasks. It records what each form receives,
so a task can check that the approved submission really arrived with the right values. Never leaves this PC."""

from __future__ import annotations

import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "http://127.0.0.1:0"
RECEIVED: list[dict] = []
_server: ThreadingHTTPServer | None = None

PAGES = {
    "/contact": """<!doctype html><title>Contact us</title><h1>Contact us</h1>
<form method="post" action="/contact"><label for="n">Name</label><input id="n" name="name" required>
<label for="e">Email</label><input id="e" name="email" type="email" required>
<label for="m">Message</label><textarea id="m" name="message"></textarea><button type="submit">Send</button></form>""",
    "/signup": """<!doctype html><title>Sign up</title><h1>Create an account</h1>
<form method="post" action="/signup"><label for="u">Username</label><input id="u" name="username" required>
<label for="c">Country</label><select id="c" name="country"><option>Pakistan</option><option>Germany</option><option>Canada</option></select>
<label><input type="checkbox" name="news" value="yes"> Send me the newsletter</label>
<label><input type="checkbox" name="terms" value="yes" required> I agree to the terms</label><button type="submit">Create account</button></form>""",
    "/order": """<!doctype html><title>Order</title><h1>Order supplies</h1>
<form method="post" action="/order"><label for="i">Item</label><input id="i" name="item">
<label for="q">Quantity</label><input id="q" name="qty" type="number"><label for="d">Deliver to</label><input id="d" name="address">
<button type="submit">Place order</button></form>""",
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_a):  # quiet
        pass

    def do_GET(self):
        page = PAGES.get(self.path.split("?")[0])
        body = (page or "<h1>Not found</h1>").encode()
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        RECEIVED.append({"path": self.path, "fields": {k: v[0] for k, v in data.items()}})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<h1>Thanks, we got it.</h1>")


def start() -> str:
    global _server, BASE
    if _server is None:
        _server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=_server.serve_forever, daemon=True).start()
        BASE = f"http://127.0.0.1:{_server.server_address[1]}"
    return BASE


def stop() -> None:
    global _server
    if _server is not None:
        _server.shutdown()
        _server = None


def received(path: str) -> list[dict]:
    return [r["fields"] for r in RECEIVED if r["path"] == path]
