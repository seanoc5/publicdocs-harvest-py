"""
Harvest Asian Development Bank Country Partnership Strategies (CPS) from adb.org, one country at a time,
and package them as bundle zips with a manifest.jsonl.

ADB has no documents API, so this reads the public series listing (server-rendered HTML, newest first) and
each document page for its date, countries, licence and main PDF. robots.txt is respected and requests to
the host are at least 5 s apart. The listing is crawled once per run, not once per country. Annexes linked
from a document page are not taken: the main PDF only. On HTTP 403 / 429 the run stops and says so.

Two subcommands:

  fetch   read the listing (stopping at the first page entirely older than --since), open the document
          pages of strategies that name a wanted country (or name none, e.g. the Pacific regional
          strategy) inside --since/--until, download each main PDF (a body that is not a PDF is skipped)
          and append one metadata line per document to <out>/meta.jsonl. --limit is per country: a
          regional strategy counts toward each member country it lists.
          Resumable: documents already in meta.jsonl with a file on disk are skipped.

  bundle  write <out>/bundles/part-NNN.zip files (each under --max-mb) holding the downloaded
          files plus a manifest.jsonl (see docs/manifest.md).

Run with uv (stdlib only):
  uv run publicdocs-adb fetch  --out ./data/adb --countries IDN,PHL --since 2021-01-01 --limit 1
  uv run publicdocs-adb bundle --out ./data/adb
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

from ..countries import countries_in_text, iso3_codes
from ..families import family_tag, publisher_type_tags
from ..http import HttpError
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots

SITE = "https://www.adb.org"
LISTING = SITE + "/documents/series/country-partnership-strategies"
MIN_DELAY = 5.0  # seconds between requests to the host
MAX_LISTING_PAGES = 40  # the series has about 26 pages; a hard stop against a runaway loop
DEFAULT_DOCTY = "Country Partnership Strategies"  # the page's Series value, used when a page lacks one


class Blocked(RuntimeError):
    """The host answered 403 / 429: stop the run, never work around it."""


def listing_url(page: int = 0) -> str:
    return LISTING + (f"?page={page}" if page else "")


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_listing(page_html: str) -> list[dict]:
    """English entries (slug, url, title, date) of one listing page, in page order.

    The listing also carries translated copies under a language prefix (``/ru/documents/...``); those are
    skipped, the English document is the record.
    """
    items = []
    for block in page_html.split('<li class="clearfix')[1:]:
        m = re.search(r'href="(/documents/[^"/?#]+)"', block)
        t = re.search(r'<h3[^>]*>(.*?)</h3>', block, re.DOTALL)
        d = re.search(r'<time datetime="(\d{4}-\d{2}-\d{2})', block)
        if not m or not t:
            continue
        items.append({
            "slug": m.group(1).rsplit("/", 1)[1],
            "url": SITE + m.group(1),
            "title": _text(t.group(1)),
            "date": d.group(1) if d else "",
        })
    return items


def _meta(page_html: str, name: str) -> str:
    m = re.search(rf'<meta name="{name}" content="([^"]*)"', page_html)
    return html.unescape(m.group(1)).strip() if m else ""


def _row(page_html: str, label: str) -> str:
    """The cell after the "Additional Details" label ``label`` (HTML of the cell), or ""."""
    m = re.search(rf'<span class="h6">(?:{label})</span></td>\s*<td[^>]*>(.*?)</td>', page_html, re.DOTALL)
    return m.group(1) if m else ""


def _items(cell: str) -> list[str]:
    return [_text(x) for x in re.findall(r'<li class="field-item">(.*?)</li>', cell, re.DOTALL) if _text(x)]


def parse_document_page(page_html: str) -> dict:
    """title, date (YYYY-MM-DD or ""), series, pdf (absolute URL or ""), countries (names as listed) and
    licence ("" when the page does not state one) from one document page. Annex links are not PDFs of the document."""
    pdf = ""
    m = re.search(r'href="(/sites/default/files/institutional-document/[^"]+\.pdf)"', page_html)
    if m:
        pdf = urllib.parse.urljoin(SITE + "/", html.unescape(m.group(1)))
    licence = ""
    cell = _row(page_html, "Licen[cs]e|Rights|Copyright")
    if cell:
        licence = _text(cell)
    else:
        m = re.search(r"\b(CC[ -]BY(?:[- ](?:NC|ND|SA))*[- ]\d\.\d(?: IGO)?)", _text(page_html))
        licence = m.group(1).replace(" ", "-", 1) if m else ""
    series = _items(_row(page_html, "Series"))
    return {
        "title": _meta(page_html, "citation_title"),
        "date": _meta(page_html, "citation_publication_date")[:10],
        "series": series[0] if series else "",
        "pdf": pdf,
        "countries": _items(_row(page_html, "Countries")),
        "licence": licence,
    }


def map_countries(page: dict) -> tuple[list[str], list[str]]:
    """(ISO3 codes, listed names that did not map). Page Countries first; the title names only when the page lists none.
    Nothing is guessed beyond what the page or title says."""
    codes: list[str] = []
    unmapped: list[str] = []
    for name in page["countries"]:
        found = iso3_codes(name)
        if not found:
            unmapped.append(name)
        codes += [c for c in found if c not in codes]
    if not page["countries"]:
        codes = countries_in_text(page["title"].split(":")[0])
    return codes, unmapped


def title_countries(title: str) -> list[str]:
    """Countries named before the colon of a listing title ("Indonesia: Country Partnership Strategy ...")."""
    return countries_in_text(title.split(":")[0]) if ":" in title else []


def slug(text: str, limit: int = 90) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return s[:limit].rstrip("-") or "untitled"


class Throttle:
    """At least ``delay`` seconds between consecutive requests."""

    def __init__(self, delay: float):
        self.delay = max(delay, MIN_DELAY)
        self.last = 0.0

    def wait(self) -> None:
        gap = self.delay - (time.monotonic() - self.last)
        if gap > 0:
            time.sleep(gap)
        self.last = time.monotonic()


def _get(url: str, robots, throttle: Throttle, timeout: int = 60) -> bytes | None:
    """Body, or None when skipped (robots, 404 and the like). Raises Blocked on 403 / 429."""
    if not robots.allowed(url):
        print(f"skip (robots.txt): {url}", file=sys.stderr)
        return None
    throttle.wait()
    try:
        return http_get(url, timeout=timeout)
    except HttpError as e:
        if e.status in (403, 429):
            raise Blocked(f"HTTP {e.status} from {url}: stopping, not working around it") from None
        print(f"skip {url}: {e}", file=sys.stderr)
    except RuntimeError as e:
        print(f"skip {url}: {e}", file=sys.stderr)
    return None


def crawl_listing(robots, throttle: Throttle, since: str | None, until: str | None) -> list[dict]:
    """Listing entries inside the window, newest first; each listing page is read once."""
    found: list[dict] = []
    for page in range(MAX_LISTING_PAGES):
        body = _get(listing_url(page), robots, throttle)
        items = parse_listing(body.decode("utf-8", "replace")) if body else []
        if not items:
            break
        found += [i for i in items if i["slug"] not in {f["slug"] for f in found}
                  and not (since and i["date"] and i["date"] < since)
                  and not (until and i["date"] and i["date"] > until)]
        if since and all(i["date"] and i["date"] < since for i in items):
            break
    return found


def cmd_fetch(args: argparse.Namespace) -> int:
    wanted = {c.strip().upper() for c in (args.countries or "").split(",") if c.strip()}
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    have = {str(r["id"]): r for r in read_meta(meta_path) if (out / r["path"]).exists()}
    robots, throttle = Robots(), Throttle(args.delay)
    added = 0
    per_country: dict[str, int] = {}
    try:
        entries = crawl_listing(robots, throttle, args.since, args.until)
        if not entries:
            print("error: no strategies read from the listing (robots.txt unreadable or disallowing, or a "
                  "Cloudflare challenge answered 403: stop here, do not work around it; try again from another host or later)",
                  file=sys.stderr)
            return 1
        with meta_path.open("a") as meta_out:
            for e in entries:
                if e["slug"] in have:
                    continue
                named = title_countries(e["title"])
                if wanted and named and not wanted & set(named):
                    continue  # names other countries only; a title naming none may be regional, so look
                body = _get(e["url"], robots, throttle)
                if body is None:
                    continue
                page = parse_document_page(body.decode("utf-8", "replace"))
                codes, unmapped = map_countries(page)
                date = page["date"] or e["date"]
                if not page["pdf"] or not date or not codes:
                    print(f"skip {e['slug']}: no main PDF, date or mapped country", file=sys.stderr)
                    continue
                if (args.since and date < args.since) or (args.until and date > args.until):
                    continue
                targets = [c for c in codes if not wanted or c in wanted]
                if not targets or all(per_country.get(c, 0) >= args.limit for c in targets):
                    continue
                if not robots.allowed(page["pdf"]):
                    print(f"skip (robots.txt): {page['pdf']}", file=sys.stderr)
                    continue
                throttle.wait()
                try:
                    data = http_get(page["pdf"])
                except HttpError as err:
                    if err.status in (403, 429):
                        raise Blocked(f"HTTP {err.status} from {page['pdf']}: stopping, not working around it") from None
                    print(f"skip {e['slug']}: {err}", file=sys.stderr)
                    continue
                except RuntimeError as err:
                    print(f"skip {e['slug']}: {err}", file=sys.stderr)
                    continue
                if not data.startswith(b"%PDF"):
                    print(f"skip {e['slug']}: not a PDF ({len(data)} bytes)", file=sys.stderr)
                    continue
                label = codes[0] if len(codes) == 1 else "REGIONAL"
                rel = f"files/adb-{label}-{date[:4]}-{slug(e['slug'])}.pdf"
                (out / rel).write_bytes(data)
                rec = {
                    "id": e["slug"],
                    "path": rel,
                    "title": page["title"] or e["title"],
                    "docty": page["series"] or DEFAULT_DOCTY,
                    "country": codes[0] if len(codes) == 1 else "",
                    "countries": codes,
                    "date": date,
                    "url": e["url"],
                    "source_url": page["pdf"],
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                if unmapped:
                    rec["countries_unmapped"] = unmapped
                if page["licence"]:
                    rec["licence"] = page["licence"]
                meta_out.write(json.dumps(rec) + "\n")
                meta_out.flush()
                have[rec["id"]] = rec
                for c in targets:
                    per_country[c] = per_country.get(c, 0) + 1
                added += 1
                print(f"[{','.join(targets)}] {date} | {rec['title'][:80]}")
    except Blocked as b:
        print(f"BLOCKED: {b}", file=sys.stderr)
        print(f"stopped: {added} new documents so far in {meta_path}")
        return 1
    print(f"done: {added} new documents, {len(have)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    docty = rec.get("docty") or DEFAULT_DOCTY
    tags = ["source:adb", f"id:adb:{rec['id']}", family_tag("adb", docty)]
    tags += publisher_type_tags(docty)  # ADB's own Series value, verbatim
    codes = rec.get("countries") or ([rec["country"]] if rec.get("country") else [])
    for c in codes:  # a regional strategy credits every member country its page lists
        tags += [f"country:{c}", f"iso3:{c}"]
    if rec.get("date"):
        tags.append(f"year:{rec['date'][:4]}")
    if rec.get("url"):
        tags.append(f"url:{rec['url']}")
    title = " ".join((rec.get("title") or "").split())
    return {"path": zip_path, "title": title, "sha256": rec["sha256"], "provenance": "third-party", "tags": tags}


def cmd_bundle(args: argparse.Namespace) -> int:
    from ..bundle import plan_parts, split_oversized, write_zip  # lazy: sources/__init__ imports this module
    from ..items import load_items

    out = Path(args.out)
    mb = 1024 * 1024
    items, too_big = split_oversized(load_items(out, "adb"), args.max_entry_mb * mb)
    for it in too_big:
        print(f"skip (over {args.max_entry_mb}MB entry cap): {it.file} {it.size // mb}MB", file=sys.stderr)
    bundles = out / "bundles"
    bundles.mkdir(exist_ok=True)
    for old in bundles.glob("part-*.zip"):
        old.unlink()
    for i, part in enumerate(plan_parts(items, args.max_mb * mb), 1):
        zp = bundles / f"part-{i:03d}.zip"
        with zp.open("wb") as fp:
            write_zip(part, fp)
        print(f"{zp}: {len(part)} files, {zp.stat().st_size // mb} MB")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True, help="output folder")
    f.add_argument("--countries", help="comma-separated ISO3 codes, e.g. IDN,PHL (default: every country listed)")
    f.add_argument("--since", help="earliest document date, YYYY-MM-DD")
    f.add_argument("--until", help="latest document date, YYYY-MM-DD")
    f.add_argument("--limit", type=int, default=2, help="new documents per country (newest first)")
    f.add_argument("--delay", type=float, default=MIN_DELAY, help=f"seconds between requests (minimum {MIN_DELAY:g})")
    b = sub.add_parser("bundle")
    b.add_argument("--out", required=True)
    b.add_argument("--max-mb", type=int, default=90, help="per-zip cap (server per-file upload cap is 100MB)")
    b.add_argument("--max-entry-mb", type=int, default=48, help="skip single files above this (server entry cap is 50MB)")
    return p


# How `publicdocs-load` runs this source (see worldbank.LOAD).
LOAD = {"args": ["countries", "since", "until", "limit", "delay"]}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return cmd_fetch(args) if args.cmd == "fetch" else cmd_bundle(args)


if __name__ == "__main__":
    sys.exit(main())
