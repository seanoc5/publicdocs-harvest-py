"""Harvest US Government Publishing Office (GovInfo) publications through the official GovInfo API.

First version: one collection at a time, ``CRPT`` (congressional committee reports) by default;
``--collection GAOREPORTS`` works the same way (GAO reports; older ones often have no PDF and are skipped).

  fetch   list a collection's packages (``/collections/<code>/<since>``, cursor-paged), download each
          package's PDF (``/packages/<id>/pdf``) and append one line per document to <out>/meta.jsonl.
          Resumable: packages already in meta.jsonl with a file on disk are skipped.

API key: GOVINFO_API_KEY (free from https://api.data.gov/signup/); without it DEMO_KEY is used, which
api.data.gov limits to about 10 requests per hour, so expect to stop early (the run is resumable). The
key is sent in the X-Api-Key header, never in a URL, so it cannot leak into logs or saved metadata.

  uv run publicdocs-govinfo fetch --out ./data/govinfo --limit 20
  publicdocs-send --out ./data/govinfo --source govinfo --config targets.toml --target t
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..http import USER_AGENT
from ..meta import read_meta
from .brave import Robots

API = "https://api.govinfo.gov"
DETAILS = "https://www.govinfo.gov/app/details/"
DEFAULT_COLLECTION = "CRPT"
DEFAULT_SINCE = "2023-01-01T00:00:00Z"


class RateLimited(RuntimeError):
    """HTTP 429 from api.data.gov: the key's hourly quota is used up."""


def api_key() -> str:
    key = os.environ.get("GOVINFO_API_KEY", "").strip()
    if not key:
        print("warning: GOVINFO_API_KEY not set, using DEMO_KEY (about 10 requests/hour); "
              "get a free key at https://api.data.gov/signup/", file=sys.stderr)
        return "DEMO_KEY"
    return key


def http_get(url: str, key: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "X-Api-Key": key})
    last: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(f"rate limited (HTTP 429) at {url}") from None
            if e.code < 500:
                raise RuntimeError(f"HTTP {e.code} from {url}") from None
            last = e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET failed after retries: {url}: {last}")


def list_url(collection: str, since: str, page_size: int) -> str:
    return f"{API}/collections/{collection}/{since}?offsetMark=*&pageSize={page_size}"


def parse_page(page: dict) -> tuple[list[dict], str | None]:
    """Packages with a usable packageId from a collection listing, plus the next page's URL (or None)."""
    pkgs = [p for p in page.get("packages") or [] if isinstance(p, dict) and p.get("packageId")]
    return pkgs, page.get("nextPage") or None


def slug(text: str, limit: int = 80) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return s[:limit].rstrip("-") or "untitled"


def record_for(pkg: dict, collection: str, rel: str, body: bytes) -> dict:
    pid = pkg["packageId"]
    return {
        "id": pid,
        "path": rel,
        "title": (pkg.get("title") or "").strip(),
        "collection": collection,
        "docty": pkg.get("docClass"),
        "congress": pkg.get("congress"),
        "date": (pkg.get("dateIssued") or "")[:10],
        "url": DETAILS + pid,
        "source_url": f"{API}/packages/{pid}/pdf",
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def cmd_fetch(args: argparse.Namespace) -> int:
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    seen = {str(r["id"]): r for r in read_meta(meta_path)}
    done = {i for i, r in seen.items() if (out / r["path"]).exists()}
    key = api_key()
    robots = Robots()
    url: str | None = list_url(args.collection, args.since, args.page_size)
    added = 0
    try:
        with meta_path.open("a") as meta_out:
            while url and added < args.limit:
                pkgs, url = parse_page(json.loads(http_get(url, key, 60)))
                time.sleep(args.delay)
                if not pkgs:
                    break
                for pkg in pkgs:
                    if added >= args.limit:
                        break
                    pid = pkg["packageId"]
                    src = f"{API}/packages/{pid}/pdf"
                    if pid in done:
                        continue
                    if not robots.allowed(src):
                        print(f"skip {pid}: disallowed by robots.txt", file=sys.stderr)
                        continue
                    try:
                        body = http_get(src, key)
                    except RuntimeError as e:
                        if isinstance(e, RateLimited):
                            raise
                        print(f"skip {pid}: {e}", file=sys.stderr)
                        continue
                    finally:
                        time.sleep(args.delay)
                    if not body.startswith(b"%PDF"):
                        print(f"skip {pid}: not a PDF ({len(body)} bytes)", file=sys.stderr)
                        continue
                    rel = f"files/govinfo-{pid}-{slug(pkg.get('title') or '')}.pdf"
                    (out / rel).write_bytes(body)
                    rec = record_for(pkg, args.collection, rel, body)
                    meta_out.write(json.dumps(rec) + "\n")
                    meta_out.flush()
                    done.add(pid)
                    seen[pid] = rec
                    added += 1
                    print(f"[{added}/{args.limit}] {rec['date']} {rec['docty']} | {pid} | {rec['title'][:80]}")
    except RateLimited as e:
        print(f"stopped: {e}. Set GOVINFO_API_KEY or wait; re-running resumes.", file=sys.stderr)
        print(f"done: {added} new documents, {len(done)} total in {meta_path} (stopped early: rate limit)")
        return 0
    print(f"done: {added} new documents, {len(done)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:govinfo", f"govinfo-id:{rec['id']}"]
    if rec.get("collection"):
        tags.append(f"collection:{rec['collection']}")
    if rec.get("docty"):
        tags.append(f"docty:{rec['docty']}")
    if rec.get("date"):
        tags.append(f"year:{rec['date'][:4]}")
    if rec.get("url"):
        tags.append(f"url:{rec['url']}")
    title = " ".join((rec.get("title") or "").split())
    return {"path": zip_path, "title": title, "sha256": rec["sha256"], "provenance": "third-party", "tags": tags}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True)
    f.add_argument("--limit", type=int, default=50, help="new documents to download this run")
    f.add_argument("--collection", default=DEFAULT_COLLECTION, help="GovInfo collection code, e.g. CRPT, GAOREPORTS")
    f.add_argument("--since", default=DEFAULT_SINCE, help="packages modified since, ISO UTC like 2023-01-01T00:00:00Z")
    f.add_argument("--page-size", type=int, default=20)
    f.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    args = p.parse_args()
    return cmd_fetch(args)


if __name__ == "__main__":
    sys.exit(main())
