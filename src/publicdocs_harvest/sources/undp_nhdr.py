"""
Harvest UNDP National Human Development Reports (NHDRs) from hdr.undp.org, one country at a time,
and package them as bundle zips with a manifest.jsonl.

hdr.undp.org has no reports API, so this reads the public "National Reports" listing and each
report's page (HTML). robots.txt is respected and requests to the host are at least 2 s apart.

Two subcommands:

  fetch   per country (ISO3): list that country's national reports, read each report page for its
          date and PDF link, keep those inside --since/--until (newest first, --limit per
          country), download the PDF (a body that is not a PDF is skipped) and append one
          metadata line per document to <out>/meta.jsonl.
          Resumable: documents already in meta.jsonl with a file on disk are skipped.

  bundle  write <out>/bundles/part-NNN.zip files (each under --max-mb) holding the downloaded
          files plus a manifest.jsonl (see docs/manifest.md).

Run with uv (stdlib only):
  uv run publicdocs-undp-nhdr fetch  --out ./data/undp_nhdr --countries BOL,KEN,VNM --since 2021-01-01 --limit 1
  uv run publicdocs-undp-nhdr bundle --out ./data/undp_nhdr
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
from datetime import datetime
from pathlib import Path

from ..countries import countries_in_text, iso3_codes
from ..families import family_tag, harvester_type_tags
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots

SITE = "https://hdr.undp.org"
LISTING = SITE + "/reports-and-publications"
NATIONAL_REPORTS = "7"  # the "National Reports" type facet
MIN_DELAY = 2.0  # seconds between requests to the host
DOCTY = "National Human Development Report"
TYPE_METHOD = "undp-nhdr-fixed-v1"  # every harvested record is an NHDR by construction of the crawl
PAGE_SIZE = 8  # items per listing page; a shorter page is the last one
MAX_LISTING_PAGES = 5


def listing_url(country_facet: str | None, page: int = 0) -> str:
    params = [(f"field_type_target_id[{NATIONAL_REPORTS}]", NATIONAL_REPORTS)]
    if country_facet:
        params.append((f"field_regions_and_countries_target_id[{country_facet}]", country_facet))
    if page:
        params.append(("page", str(page)))
    return LISTING + "?" + urllib.parse.urlencode(params)


def parse_country_facets(page_html: str) -> dict[str, str]:
    """ISO3 -> facet id, from the listing's country checkboxes. Regions and unknown names are dropped."""
    out: dict[str, str] = {}
    for fid, label in re.findall(r'edit-field-regions-and-countries-target-id-(\d+)" class="option">([^<]*)', page_html):
        codes = iso3_codes(html.unescape(label).replace("&", "and").strip())
        if len(codes) == 1:
            out.setdefault(codes[0], fid)
    return out


def parse_listing(page_html: str) -> list[dict]:
    """Report entries (slug, url, title, tagline) of one listing page, in page order."""
    items = []
    for block in page_html.split('<li class="view-item">')[1:]:
        m = re.search(r'href="(?:https://hdr\.undp\.org)?/content/([^"/?#]+)"', block)
        t = re.search(r'<h3 class="title">(.*?)</h3>', block, re.DOTALL)
        if not m or not t:
            continue
        tag = re.search(r'class="tagline"><em>(.*?)</em>', block, re.DOTALL)
        items.append({
            "slug": m.group(1),
            "url": f"{SITE}/content/{m.group(1)}",
            "title": _text(t.group(1)),
            "tagline": _text(tag.group(1)) if tag else "",
        })
    return items


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_report_page(page_html: str) -> dict:
    """``date`` (YYYY-MM-DD or "") and ``pdfs`` ((absolute URL, link text) pairs, page order) from one report page."""
    date = ""
    m = re.search(r'post-date">\s*Posted on:\s*([A-Za-z]+ \d{1,2}, \d{4})', page_html)
    if m:
        try:
            date = datetime.strptime(m.group(1), "%B %d, %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    pdfs: list[tuple[str, str]] = []
    for href, label in re.findall(r'<a href="([^"]*\.pdf[^"]*)"[^>]*>(.*?)</a>', page_html, re.DOTALL):
        url = urllib.parse.urljoin(SITE + "/", html.unescape(href))
        if url not in [u for u, _ in pdfs]:
            pdfs.append((url, _text(label)))
    return {"date": date, "pdfs": pdfs}


def pick_pdf(pdfs: list[tuple[str, str]]) -> str | None:
    """The report's main PDF: not a global-report file (listed on every country's page), preferring the
    English full report, then any full report, then English, then the first remaining file."""
    own = [(u, label) for u, label in pdfs if "global-report-document" not in u and "/sites/default/files/20" not in u]

    def rank(p: tuple[str, str]) -> tuple[int, int]:
        label = p[1].lower()
        kind = 0 if "full" in label else 2 if "summary" in label or "overview" in label else 1
        other_language = "english" not in label and bool(re.search(r"\([a-z]+\)", label))
        return kind, int(other_language)

    own.sort(key=rank)
    return own[0][0] if own else None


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
    if not robots.allowed(url):
        print(f"skip (robots.txt): {url}", file=sys.stderr)
        return None
    throttle.wait()
    try:
        return http_get(url, timeout=timeout)
    except RuntimeError as e:
        print(f"skip {url}: {e}", file=sys.stderr)
        return None


def list_country(facet: str, robots, throttle: Throttle) -> list[dict]:
    items: list[dict] = []
    for page in range(MAX_LISTING_PAGES):
        body = _get(listing_url(facet, page), robots, throttle)
        if body is None:
            break
        batch = parse_listing(body.decode("utf-8", "replace"))
        items.extend(b for b in batch if b["slug"] not in {i["slug"] for i in items})
        if len(batch) < PAGE_SIZE:
            break
    return items


def read_report(it: dict, robots, throttle: Throttle) -> dict | None:
    """``it`` plus ``date`` and ``pdf`` from its report page; None when unreadable or without a usable PDF."""
    body = _get(it["url"], robots, throttle)
    if body is None:
        return None
    page = parse_report_page(body.decode("utf-8", "replace"))
    pdf = pick_pdf(page["pdfs"])
    return {**it, "date": page["date"], "pdf": pdf} if pdf and page["date"] else None


def recent_untagged(robots, throttle: Throttle, since: str | None, max_pages: int,
                    only: set[str] | None = None) -> dict[str, list[dict]]:
    """ISO3 -> reports found by name in the title/tagline, walking the unfiltered listing newest first.

    Recent reports are often not tagged with a country on the site, so the per-country listing misses
    them. Without ``only``, stops after two consecutive pages with nothing on or after ``since``; with it,
    reads the listing pages up to ``max_pages`` (cheap: report pages are opened only for ``only``).
    """
    found: dict[str, list[dict]] = {}
    old_pages = 0
    for page in range(max_pages):
        body = _get(listing_url(None, page), robots, throttle)
        items = parse_listing(body.decode("utf-8", "replace")) if body else []
        if not items:
            break
        recent = 0
        for it in items:
            codes = countries_in_text(f"{it['title']} {it['tagline']}")
            if len(codes) != 1:  # none (global/regional) or ambiguous: leave to the per-country listing
                continue
            if only and codes[0] not in only:
                continue
            rep = read_report(it, robots, throttle)
            if rep and (not since or rep["date"] >= since):
                recent += 1
                found.setdefault(codes[0], []).append(rep)
        old_pages = 0 if recent else old_pages + 1
        if since and not only and old_pages >= 2:  # with --countries, off-target pages say nothing about age
            break
        if len(items) < PAGE_SIZE:
            break
    return found


def country_reports(facet: str | None, extra: list[dict], robots, throttle: Throttle, since: str | None,
                    until: str | None, skip: set[str]) -> list[dict]:
    """Reports of one country inside the date window, newest first, each with ``date`` and ``pdf``."""
    found = {r["slug"]: r for r in extra}
    for it in list_country(facet, robots, throttle) if facet else []:
        if it["slug"] in skip or it["slug"] in found:
            continue
        rep = read_report(it, robots, throttle)
        if rep:
            found[it["slug"]] = rep
    inside = [r for r in found.values() if r["slug"] not in skip
              and not (since and r["date"] < since) and not (until and r["date"] > until)]
    return sorted(inside, key=lambda r: r["date"], reverse=True)


def cmd_fetch(args: argparse.Namespace) -> int:
    wanted = [c.strip().upper() for c in (args.countries or "").split(",") if c.strip()]
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    have = {str(r["id"]): r for r in read_meta(meta_path) if (out / r["path"]).exists()}

    robots, throttle = Robots(), Throttle(args.delay)
    body = _get(listing_url(None), robots, throttle)
    if body is None:
        print("error: cannot read the national reports listing", file=sys.stderr)
        return 1
    facets = parse_country_facets(body.decode("utf-8", "replace"))
    # Reports named after a country but not tagged with it on the site (mostly the newest ones).
    untagged = recent_untagged(robots, throttle, args.since, args.max_listing_pages, set(wanted))
    targets = [c for c in wanted if c in facets or c in untagged] if wanted else sorted(set(facets) | set(untagged))
    for c in wanted:
        if c not in targets:
            print(f"no national reports listed for {c}", file=sys.stderr)
    added = 0
    with meta_path.open("a") as meta_out:
        for iso3 in targets:
            print(f"== {iso3} ==")
            reports = country_reports(facets.get(iso3), untagged.get(iso3, []), robots, throttle, args.since,
                                      args.until, set(have))
            n = 0
            for r in reports:
                if n >= args.limit:
                    break
                if not robots.allowed(r["pdf"]):
                    print(f"skip (robots.txt): {r['pdf']}", file=sys.stderr)
                    continue
                throttle.wait()
                try:
                    data = http_get(r["pdf"])
                except RuntimeError as e:
                    print(f"skip {r['slug']}: {e}", file=sys.stderr)
                    continue
                if not data.startswith(b"%PDF"):
                    print(f"skip {r['slug']}: not a PDF ({len(data)} bytes)", file=sys.stderr)
                    continue
                rel = f"files/nhdr-{iso3}-{r['date'][:4]}-{slug(r['slug'])}.pdf"
                (out / rel).write_bytes(data)
                rec = {
                    "id": r["slug"],
                    "path": rel,
                    "title": r["tagline"] and f"{r['title']} ({r['tagline']})" or r["title"],
                    "docty": DOCTY,
                    "country": iso3,
                    "date": r["date"],
                    "url": r["url"],
                    "source_url": r["pdf"],
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                meta_out.write(json.dumps(rec) + "\n")
                meta_out.flush()
                have[rec["id"]] = rec
                n += 1
                added += 1
                print(f"[{iso3} {n}/{args.limit}] {rec['date']} | {r['title'][:80]}")
    print(f"done: {added} new documents, {len(have)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:undp_nhdr", f"id:undp_nhdr:{rec['id']}", family_tag("undp_nhdr", rec.get("docty") or DOCTY)]
    tags += harvester_type_tags(rec.get("docty") or DOCTY, TYPE_METHOD)  # UNDP supplies no type field; we assign it
    if rec.get("country"):  # an ISO3 code
        tags += [f"country:{rec['country']}", f"iso3:{rec['country']}"]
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
    items, too_big = split_oversized(load_items(out, "undp_nhdr"), args.max_entry_mb * mb)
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
    f.add_argument("--countries", help="comma-separated ISO3 codes, e.g. BOL,KEN,VNM (default: every country listed)")
    f.add_argument("--since", help="earliest report date, YYYY-MM-DD")
    f.add_argument("--until", help="latest report date, YYYY-MM-DD")
    f.add_argument("--limit", type=int, default=5, help="new documents per country (newest first)")
    f.add_argument("--max-listing-pages", type=int, default=15,
                   help="newest-first listing pages to scan for reports not tagged with a country")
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
