"""Simple Brave Search discovery: run queries (optionally with Goggles), download each hit as-is.

Simple on purpose: a plain HTTP GET per result, no page cleanup, no rendering, no caching beyond "already
have it". Anything smarter belongs in the system you send the files to. Needs a Brave Search API key in
BRAVE_API_KEY (https://brave.com/search/api/).

  publicdocs-brave fetch --out ./data/brave --query "natural capital accounting" --goggle https://.../my.goggle
  publicdocs-brave fetch --out ./data/brave --queries-file queries.txt --count 10

Each saved hit appends one line to <out>/meta.jsonl; ids are ``brave:<first 16 hex of sha256(url)>``, so the
same URL found by two queries is fetched once.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from pathlib import Path

from ..http import USER_AGENT
from ..meta import read_meta

API = "https://api.search.brave.com/res/v1"
EXTENSIONS = {"application/pdf": ".pdf", "text/html": ".html", "application/xhtml+xml": ".html", "text/plain": ".txt"}


def url_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def search(query: str, key: str, count: int, goggles: list[str], api: str = API) -> list[dict]:
    params = [("q", query), ("count", str(count)), ("text_decorations", "false")]
    params += [("goggles", g) for g in goggles[:3]]  # Brave accepts at most 3
    req = urllib.request.Request(f"{api}/web/search?{urllib.parse.urlencode(params)}", headers={
        "Accept": "application/json", "X-Subscription-Token": key, "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    return [r for r in (data.get("web") or {}).get("results") or [] if r.get("url")]


class Robots:
    """robots.txt check per host, fetched with this project's User-Agent.

    Python's RobotFileParser.read() sends its own default User-Agent, which some hosts refuse (403) and
    RobotFileParser then treats as "disallow everything". So fetch it ourselves: 404/410 or unreachable
    means allowed (the usual crawler convention), 401/403 means not allowed, 200 is parsed.
    """

    def __init__(self):
        self.cache: dict[str, urllib.robotparser.RobotFileParser | bool] = {}

    def _load(self, host: str) -> urllib.robotparser.RobotFileParser | bool:
        req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read(512 * 1024).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code not in (401, 403)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return True
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(text.splitlines())
        return rp

    def allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self.cache:
            self.cache[host] = self._load(host)
        rule = self.cache[host]
        return rule if isinstance(rule, bool) else rule.can_fetch(USER_AGENT, url)


def download(url: str, max_bytes: int) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        ctype = (resp.headers.get_content_type() or "").lower()
        body = resp.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError(f"larger than {max_bytes // (1024 * 1024)}MB")
    return body, ctype


def cmd_fetch(args: argparse.Namespace) -> int:
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        raise SystemExit("set BRAVE_API_KEY to a Brave Search API key")
    queries = list(args.query or [])
    if args.queries_file:
        queries += [q.strip() for q in Path(args.queries_file).read_text().splitlines() if q.strip()]
    if not queries:
        raise SystemExit("give --query and/or --queries-file")
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    seen = {r["id"] for r in read_meta(out / "meta.jsonl")}
    robots = Robots()
    saved = 0
    with (out / "meta.jsonl").open("a") as meta:
        for q in queries:
            hits = search(q, key, args.count, args.goggle or [], args.api)
            print(f"{q!r}: {len(hits)} results")
            time.sleep(args.delay)
            for rank, hit in enumerate(hits, 1):
                url = hit["url"]
                doc_id = url_id(url)
                if doc_id in seen:
                    continue
                if not robots.allowed(url):
                    print(f"  skip (robots.txt): {url}", file=sys.stderr)
                    continue
                try:
                    body, ctype = download(url, args.max_mb * 1024 * 1024)
                except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
                    print(f"  skip ({e}): {url}", file=sys.stderr)
                    continue
                finally:
                    time.sleep(args.delay)
                ext = EXTENSIONS.get(ctype)
                if not ext:
                    print(f"  skip (content type {ctype or 'unknown'}): {url}", file=sys.stderr)
                    continue
                rel = f"files/brave-{doc_id}{ext}"
                (out / rel).write_bytes(body)
                rec = {
                    "id": doc_id, "path": rel, "url": url, "title": hit.get("title") or "",
                    "description": hit.get("description") or "", "query": q, "rank": rank,
                    "goggles": args.goggle or [], "content_type": ctype, "bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
                meta.write(json.dumps(rec) + "\n")
                meta.flush()
                seen.add(doc_id)
                saved += 1
                print(f"  [{saved}] {rank}. {rec['title'][:80]} ({len(body) // 1024} KB)")
    print(f"done: {saved} new documents in {out / 'meta.jsonl'}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    host = urllib.parse.urlsplit(rec["url"]).netloc
    tags = ["source:brave", f"site:{host}", f"query:{rec['query']}", f"url:{rec['url']}"]
    if rec.get("fetched_at"):
        tags.append(f"year:{rec['fetched_at'][:4]}")
    title = " ".join((rec.get("title") or "").split())
    return {"path": zip_path, "title": title, "sha256": rec["sha256"], "provenance": "third-party", "tags": tags}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True)
    f.add_argument("--query", action="append", help="repeatable")
    f.add_argument("--queries-file", help="one query per line")
    f.add_argument("--goggle", action="append", help="Goggle URL or inline rules; repeatable, at most 3")
    f.add_argument("--count", type=int, default=10, help="results per query (Brave max 20)")
    f.add_argument("--max-mb", type=int, default=25, help="skip downloads larger than this")
    f.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    f.add_argument("--api", default=API, help=argparse.SUPPRESS)
    args = p.parse_args()
    return cmd_fetch(args)


if __name__ == "__main__":
    sys.exit(main())
