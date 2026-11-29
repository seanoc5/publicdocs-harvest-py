"""corpusminder target: posts zip bundles (files + manifest.jsonl) to ``POST /api/corpus``.

The bundle is appended to the caller's corpus with that name (created on first use). Authenticate with a
corpusminder API key, read from the environment variable named in the target config (never the key itself).
Limits follow corpusminder's defaults: 100MB per uploaded file, 50MB per archive entry.
"""

from __future__ import annotations

import io
import json
import os

from ..bundle import write_zip
from ..http import multipart, post
from ..items import Item
from .base import BatchLimits, Sender


class CorpusminderSender(Sender):
    def __init__(self, url: str, corpus: str, api_key_env: str, max_mb: int = 90, max_entry_mb: int = 48,
                 max_items: int = 200, **_):
        self.url = url.rstrip("/")
        self.corpus = corpus
        key = os.environ.get(api_key_env)
        if not key:
            raise SystemExit(f"set {api_key_env} to a corpusminder API key")
        self.headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        self.limits = BatchLimits(max_items=max_items, max_bytes=max_mb * 1024 * 1024,
                                  max_entry_bytes=max_entry_mb * 1024 * 1024)

    def build_request(self, items: list[Item]) -> tuple[bytes, str]:
        buf = io.BytesIO()
        write_zip(items, buf)
        return multipart({"name": self.corpus}, [("files", "bundle.zip", buf.getvalue(), "application/zip")])

    def send_batch(self, items: list[Item]) -> list[dict]:
        body, ctype = self.build_request(items)
        resp = json.loads(post(f"{self.url}/api/corpus", body, {"Content-Type": ctype, **self.headers}) or b"{}")
        receipt = {"corpus_id": resp.get("corpusId"), "job_id": resp.get("jobId")}
        return [receipt for _ in items]
