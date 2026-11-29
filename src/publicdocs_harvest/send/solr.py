"""Generic Solr target via Solr Cell (``/update/extract``): Solr extracts the text itself with Tika.

The "hello harvesting" example: point it at any Solr core/collection with the extracting handler enabled.
Fields: ``id``, ``title``, ``source_s``, ``url_s``, ``sha256_s``, ``tags_ss`` (dynamic-field names, so the
default configset accepts them without schema changes).
"""

from __future__ import annotations

import os
import urllib.parse

from ..http import post
from ..items import Item
from .base import BatchLimits, Sender


class SolrSender(Sender):
    def __init__(self, url: str, commit_within_ms: int = 10_000, auth_env: str | None = None, **_):
        self.url = url.rstrip("/")
        self.commit_within_ms = commit_within_ms
        self.headers = {}
        if auth_env:  # value "user:password", sent as basic auth
            import base64

            cred = os.environ.get(auth_env)
            if not cred:
                raise SystemExit(f"set {auth_env} to user:password for Solr basic auth")
            self.headers["Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
        self.limits = BatchLimits(max_items=1)

    def params(self, item: Item) -> list[tuple[str, str]]:
        tags = item.tags
        url = next((t[4:] for t in tags if t.startswith("url:")), None)
        source = item.id.split(":", 1)[0]
        p = [
            ("literal.id", item.id),
            ("literal.title", item.title),
            ("literal.source_s", source),
            ("literal.sha256_s", item.sha256),
            ("resource.name", item.entry["path"]),
            ("commitWithin", str(self.commit_within_ms)),
            ("wt", "json"),
        ]
        if url:
            p.append(("literal.url_s", url))
        p += [("literal.tags_ss", t) for t in tags]
        return p

    def send_batch(self, items: list[Item]) -> list[dict]:
        receipts = []
        for it in items:
            q = urllib.parse.urlencode(self.params(it))
            post(f"{self.url}/update/extract?{q}", it.file.read_bytes(),
                 {"Content-Type": "application/octet-stream", **self.headers})
            receipts.append({"solr_id": it.id})
        return receipts
