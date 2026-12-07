"""Harvest US Government Publishing Office (GovInfo) publications through the official GovInfo API.

First version: one collection at a time, ``CRPT`` (congressional committee reports) by default;
``--collection GAOREPORTS`` works the same way (GAO reports; older ones often have no PDF and are skipped).

  fetch   list a collection's packages (``/collections/<code>/<since>``, cursor-paged), download each
          package's PDF (``/packages/<id>/pdf``) and append one line per document to <out>/meta.jsonl.
          Resumable: packages already in meta.jsonl with a file on disk are skipped.

With --query the official Search Service (``POST /search``) picks the packages, within the collection and
--since date, paged by offset mark; each is then downloaded as in the listing path, plus one request to
``/packages/<id>/summary`` (made before the PDF, so a used-up quota costs no download) for the docClass and
congress that search results do not carry.
Note --since differs: "modified since" for the listing, "published on or after" with --query.

API key: GOVINFO_API_KEY (free from https://api.data.gov/signup/); without it DEMO_KEY is used, which
api.data.gov limits to about 10 requests per hour, so expect to stop early (the run is resumable). The
key is sent in the X-Api-Key header, never in a URL, so it cannot leak into logs or saved metadata.

  uv run publicdocs-govinfo fetch --out ./data/govinfo --limit 20
  uv run publicdocs-govinfo fetch --out ./data/govinfo-bolivia --query "Bolivia" --limit 20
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
from pathlib import Path

from ..families import publisher_type_tags
from ..http import HttpError, get, post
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


def api_get(url: str, key: str, timeout: int = 120) -> bytes:
    """Shared retrying GET with the API key header; 429 (hourly quota used up) raises RateLimited, not retried."""
    try:
        return get(url, timeout=timeout, headers={"X-Api-Key": key}, retry_429=False)
    except HttpError as e:
        if e.status == 429:
            raise RateLimited(f"rate limited (HTTP 429) at {url}") from None
        raise


def list_url(collection: str, since: str, page_size: int) -> str:
    return f"{API}/collections/{collection}/{since}?offsetMark=*&pageSize={page_size}"


def search_body(query: str, collection: str, since: str, page_size: int, offset_mark: str) -> dict:
    """Request body for ``POST /search``: the query within one collection and the publish-date window."""
    day = since[:10]
    return {
        "query": f"({query}) AND collection:({collection}) AND publishdate:range({day},)",
        "pageSize": page_size,
        "offsetMark": offset_mark,
        "sorts": [{"field": "score", "sortOrder": "DESC"}],
        "historical": True,
        "resultLevel": "default",
    }


def parse_search(page: dict) -> tuple[list[dict], str | None]:
    """Distinct packages (one per packageId; granule hits collapse) from a search response, plus its offset mark."""
    pkgs: dict[str, dict] = {}
    for r in page.get("results") or []:
        if isinstance(r, dict) and r.get("packageId"):
            pkgs.setdefault(r["packageId"], r)
    return list(pkgs.values()), page.get("offsetMark") or None


def api_search(body: dict, key: str, timeout: int = 60) -> dict:
    """Search Service call; 429 raises RateLimited, as in api_get.

    ``retries=1`` (one attempt): http.post would otherwise retry 429 with waits of up to 120 s, stalling a run
    whose DEMO_KEY quota is used up, whereas api_get stops at once.
    """
    try:
        raw = post(f"{API}/search", json.dumps(body).encode(),
                   {"X-Api-Key": key, "Content-Type": "application/json", "Accept": "application/json"},
                   timeout=timeout, retries=1)
    except HttpError as e:
        if e.status == 429:
            raise RateLimited("rate limited (HTTP 429) at /search") from None
        raise
    return json.loads(raw)


def package_pages(args: argparse.Namespace, key: str):
    """Yield lists of packages: collection listing by default, Search Service results with --query."""
    query = getattr(args, "query", None)
    if not query:
        url: str | None = list_url(args.collection, args.since, args.page_size)
        while url:
            pkgs, url = parse_page(json.loads(api_get(url, key, 60)))
            yield pkgs
            if not pkgs:
                return
        return
    mark: str | None = "*"
    while mark:
        pkgs, nxt = parse_search(api_search(search_body(query, args.collection, args.since, args.page_size, mark), key))
        yield pkgs
        if not pkgs or nxt == mark:
            return
        mark = nxt


def fill_from_summary(pkg: dict, key: str) -> dict:
    """Search results lack docClass and congress; take them (and any other missing field) from the package summary.

    Packages from the collection listing already carry them, so no request is made then. A failed summary
    (other than a 429, which propagates) leaves the package as it was: the record is saved with empty fields.
    """
    wanted = ("docClass", "congress", "title", "dateIssued")
    if all(pkg.get(k) for k in wanted[:2]):
        return pkg
    try:
        summary = json.loads(api_get(f"{API}/packages/{pkg['packageId']}/summary", key, 60))
    except RateLimited:
        raise
    except (RuntimeError, ValueError) as e:
        print(f"warning: no summary for {pkg['packageId']}: {e}", file=sys.stderr)
        return pkg
    if not isinstance(summary, dict):
        return pkg
    return {**{k: summary[k] for k in wanted if summary.get(k)}, **{k: v for k, v in pkg.items() if v}}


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
    added = 0
    try:
        with meta_path.open("a") as meta_out:
            for pkgs in package_pages(args, key):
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
                    # Summary first: a 429 here must not cost a PDF download that the next run repeats.
                    try:
                        pkg = fill_from_summary(pkg, key)
                    finally:
                        time.sleep(args.delay)
                    try:
                        body = api_get(src, key)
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
                if added >= args.limit:
                    break
    except RateLimited as e:
        print(f"stopped: {e}. Set GOVINFO_API_KEY or wait; re-running resumes.", file=sys.stderr)
        print(f"done: {added} new documents, {len(done)} total in {meta_path} (stopped early: rate limit)")
        return 0
    print(f"done: {added} new documents, {len(done)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:govinfo", f"id:govinfo:{rec['id']}", f"govinfo-id:{rec['id']}"]
    if rec.get("collection"):
        tags.append(f"collection:{rec['collection']}")
    tags.extend(publisher_type_tags(rec.get("docty")))  # GovInfo's own ``docClass``
    if rec.get("date"):
        tags.append(f"year:{rec['date'][:4]}")
    if rec.get("url"):
        tags.append(f"url:{rec['url']}")
    title = " ".join((rec.get("title") or "").split())
    return {"path": zip_path, "title": title, "sha256": rec["sha256"], "provenance": "third-party", "tags": tags}


# Not run by `publicdocs-load`: the reason shown when the loader lists skipped sources.
LOAD_SKIP = "query/collection-driven (needs a GovInfo collection or query), not country-driven"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True)
    f.add_argument("--limit", type=int, default=50, help="new documents to download this run")
    f.add_argument("--collection", default=DEFAULT_COLLECTION, help="GovInfo collection code, e.g. CRPT, GAOREPORTS")
    f.add_argument("--query", help="only packages matching this GovInfo Search Service query (e.g. Bolivia)")
    f.add_argument("--since", default=DEFAULT_SINCE, help="ISO UTC date like 2023-01-01T00:00:00Z: packages MODIFIED since then; with --query, PUBLISHED on or after that day (only the date part is used)")
    f.add_argument("--page-size", type=int, default=20)
    f.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    args = p.parse_args(argv)
    return cmd_fetch(args)


if __name__ == "__main__":
    sys.exit(main())
