import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


@pytest.fixture
def wb_folder(tmp_path):
    """A tiny World Bank source folder: two files and their meta.jsonl."""
    (tmp_path / "files").mkdir()
    lines = []
    for n in (1, 2):
        body = f"%PDF-1.4 doc {n}".encode()
        rel = f"files/wb-{n}-doc.pdf"
        (tmp_path / rel).write_bytes(body)
        lines.append(json.dumps({
            "id": str(n), "path": rel, "title": f"Doc {n}", "docty": "Policy Note", "country": "Kenya",
            "date": "2024-01-01", "topic": "natural capital", "url": f"https://example.org/{n}",
            "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
        }))
    (tmp_path / "meta.jsonl").write_text("\n".join(lines) + "\n")
    return tmp_path


@pytest.fixture
def fake_server():
    """Records every POST; replies with the JSON in ``reply`` (a dict, settable by the test)."""
    calls = []
    state = {"reply": {}, "status": 200, "get": {}, "statuses": [], "headers": {}}
    # statuses: if non-empty, POST replies pop from it first (then fall back to ``status``);
    # headers: extra response headers for those replies  # get: path -> (status, content-type, body bytes)

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            calls.append({"path": self.path, "headers": dict(self.headers), "body": self.rfile.read(n)})
            out = json.dumps(state["reply"]).encode()
            status = state["statuses"].pop(0) if state["statuses"] else state["status"]
            self.send_response(status)
            for k, v in state["headers"].items():
                self.send_header(k, v)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            calls.append({"path": self.path, "headers": dict(self.headers), "method": "GET"})
            route = self.path.split("?", 1)[0]
            status, ctype, body = state["get"].get(route, (404, "text/plain", b"not found"))
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}", calls, state
    srv.shutdown()
