"""
Harvest OECD Economic Surveys (one country survey per edition) and package them as bundle zips.

OECD has no publications API. Discovery and metadata come from Crossref's REST API (official, keyless): the
surveys are DOIs under prefix 10.1787 titled "OECD Economic Surveys: <Country> <Year>". Crossref items carry no
PDF links, so for each survey the PDF is looked for in two places: OpenAlex's ``pdf_url`` for the DOI, then the
oecd.org landing page Crossref gives (a ``citation_pdf_url`` meta tag or a .pdf link). Every oecd.org URL is
checked against robots.txt first and requests to one host are at least 2 s apart; a body that is not a PDF is
skipped. Nothing here gets around a bot wall: a 403, a challenge page or a robots.txt "Disallow" skips the survey.

Known blocker (checked 2026-12-04): OECD's robots.txt disallows ``/content/dam/oecd/``, where the PDFs live,
and the landing pages answer 403 to this client, so a live run records the skips and downloads nothing.

Two subcommands:

  fetch   find surveys on Crossref (``--since``/``--until`` window), keep those for the ``--countries`` (ISO3,
          default: every country a survey names), newest first, ``--limit`` new PDFs per country, and append
          one metadata line per document to <out>/meta.jsonl. Resumable: surveys already in meta.jsonl with a
          file on disk are skipped.

  bundle  write <out>/bundles/part-NNN.zip files (each under --max-mb) holding the downloaded files plus a
          manifest.jsonl (see docs/manifest.md).

Run with uv (stdlib only):
  uv run publicdocs-oecd-surveys fetch  --out ./data/oecd_surveys --countries COL,AUS,BGR --since 2021-01-01 --limit 1
  uv run publicdocs-oecd-surveys bundle --out ./data/oecd_surveys
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

from ..countries import iso3_codes, name_for_iso3
from ..families import family_tag, harvester_type_tags
from ..http import HttpError
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots

CROSSREF = "https://api.crossref.org/works"
OPENALEX = "https://api.openalex.org/works/doi:"
PREFIX = "10.1787"
SERIES = "OECD Economic Surveys"
TITLE_RE = re.compile(r"^OECD Economic Surveys:\s*(.+?)\s+(\d{4})\s*$")  # English titles; translations are skipped
ALIASES = {"korea": "KOR"}  # OECD's short name; countries.py keeps plain "Korea" unmapped (it could mean the DPRK)
MIN_DELAY = 2.0  # floor for seconds between requests to one oecd.org host
DOCTY = "Economic Survey"
TYPE_METHOD = "oecd-surveys-fixed-v1"  # every harvested record is an Economic Survey by construction of the query
MAX_MISSES = 2  # consecutive surveys of one country without a PDF before its older editions are left alone
MAX_PAGES = 20  # Crossref cursor pages (1000 items each) read before giving up


def crossref_page(since: str | None, until: str | None, cursor: str, rows: int = 1000) -> dict:
    flt = ["type:book"]
    if since:
        flt.append(f"from-pub-date:{since}")
    if until:
        flt.append(f"until-pub-date:{until}")
    params = {
        "query.container-title": SERIES,
        "filter": ",".join(flt),
        "rows": str(rows),
        "cursor": cursor,
        "select": "DOI,title,issued,resource,container-title",
    }
    return json.loads(http_get(CROSSREF + "?" + urllib.parse.urlencode(params), timeout=90))


def issued_date(item: dict) -> str:
    parts = ((item.get("issued") or {}).get("date-parts") or [[]])[0]
    return "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts))


def survey_country(title: str) -> tuple[str | None, str | None]:
    """(ISO3, edition year) from "OECD Economic Surveys: <Country> <Year>"; (None, None) for any other title,
    and (None, year) for a name that is not one country (Euro Area, European Union)."""
    m = TITLE_RE.match(" ".join(title.split()))
    if not m:
        return None, None
    name, year = m.groups()
    code = ALIASES.get(name.casefold())
    if not code:
        codes = iso3_codes(name)
        code = codes[0] if len(codes) == 1 else None
    return code, year


def parse_surveys(items: list[dict]) -> list[dict]:
    """Survey records (doi, title, country, date, url) from Crossref items; other titles and DOIs are dropped."""
    out = []
    for it in items:
        doi = it.get("DOI") or ""
        title = ((it.get("title") or [""])[0]).strip()
        iso3, _ = survey_country(title)
        if not doi.startswith(PREFIX + "/") or not iso3:
            continue
        url = ((it.get("resource") or {}).get("primary") or {}).get("URL")
        out.append({"doi": doi, "title": " ".join(title.split()), "country": iso3, "date": issued_date(it), "url": url})
    return out


def discover(since: str | None, until: str | None, page=crossref_page, delay: float = 1.0) -> list[dict]:
    """Every survey in the window, one per DOI. Crossref's container query is fuzzy (it also returns other
    OECD series), so the pages are read in full and filtered by title."""
    seen: dict[str, dict] = {}
    cursor = "*"
    for _ in range(MAX_PAGES):
        msg = page(since, until, cursor)["message"]
        items = msg.get("items") or []
        for s in parse_surveys(items):
            seen.setdefault(s["doi"], s)
        cursor = msg.get("next-cursor") or ""
        if not items or not cursor:
            break
        time.sleep(delay)
    return list(seen.values())


class _PdfLinks(HTMLParser):
    """``citation_pdf_url`` meta values and hrefs whose path ends in .pdf, in page order."""

    def __init__(self):
        super().__init__()
        self.meta: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or "").lower() == "citation_pdf_url" and a.get("content"):
            self.meta.append(a["content"])
        elif tag == "a" and a.get("href") and urllib.parse.urlsplit(a["href"]).path.lower().endswith(".pdf"):
            self.links.append(a["href"])


def landing_pdfs(page_html: str, page_url: str) -> list[str]:
    """Absolute http(s) PDF URLs on a landing page, the publisher's meta tag first, without duplicates."""
    p = _PdfLinks()
    p.feed(page_html)
    urls: list[str] = []
    for href in p.meta + p.links:
        url = urllib.parse.urljoin(page_url, href.strip())
        if urllib.parse.urlsplit(url).scheme in ("http", "https") and url not in urls:
            urls.append(url)
    return urls


def openalex_pdf(work: dict) -> list[str]:
    """PDF URLs OpenAlex knows for a work: the best open-access location first, then the other locations."""
    locs = [work.get("best_oa_location") or {}] + list(work.get("locations") or [])
    urls: list[str] = []
    for loc in locs:
        url = loc.get("pdf_url")
        if url and urllib.parse.urlsplit(url).scheme in ("http", "https") and url not in urls:
            urls.append(url)
    return urls


class HostThrottle:
    """At least ``delay`` seconds between consecutive requests to the same host."""

    def __init__(self, delay: float):
        self.delay = max(delay, MIN_DELAY)
        self.last: dict[str, float] = {}

    def wait(self, url: str) -> None:
        host = urllib.parse.urlsplit(url).netloc
        gap = self.delay - (time.monotonic() - self.last.get(host, float("-inf")))
        if gap > 0:
            time.sleep(gap)
        self.last[host] = time.monotonic()


def _fetch(url: str, robots, throttle: HostThrottle, why: str) -> bytes | None:
    """GET an oecd.org URL after the robots.txt check and the per-host delay; None (and a stderr line naming
    the URL and the status) when disallowed or refused."""
    if not robots.allowed(url):
        print(f"skip (robots.txt) {why}: {url}", file=sys.stderr)
        return None
    throttle.wait(url)
    try:
        return http_get(url)
    except HttpError as e:  # no body: a bot-wall answer is a page of HTML
        print(f"skip {why}: HTTP {e.status} from {url}", file=sys.stderr)
        return None
    except RuntimeError as e:  # retries exhausted; the message names the URL
        print(f"skip {why}: {e}", file=sys.stderr)
        return None


def find_pdf(survey: dict, robots, throttle: HostThrottle, api_delay: float, openalex: str = OPENALEX
             ) -> tuple[bytes, str] | None:
    """(PDF bytes, the URL they came from) for one survey, or None. OpenAlex candidates come first, then the
    landing page's; a candidate that is robots-disallowed, refused or not a PDF falls through to the next."""
    doi = survey["doi"]
    tried: set[str] = set()

    def attempt(url: str) -> tuple[bytes, str] | None:
        if url in tried:
            return None
        tried.add(url)
        body = _fetch(url, robots, throttle, f"{doi} pdf")
        if body is None:
            return None
        if not body.startswith(b"%PDF"):
            print(f"skip {doi}: not a PDF ({len(body)} bytes): {url}", file=sys.stderr)
            return None
        return body, url

    try:
        work = json.loads(http_get(openalex + urllib.parse.quote(doi, safe="/") + "?select=best_oa_location,locations",
                                   timeout=60))
        candidates = openalex_pdf(work)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"note {doi}: OpenAlex lookup failed ({e})", file=sys.stderr)
        candidates = []
    finally:
        time.sleep(api_delay)
    if not candidates:
        print(f"note {doi}: OpenAlex has no PDF URL", file=sys.stderr)
    for url in candidates:
        got = attempt(url)
        if got:
            return got
    land = survey.get("url")
    if land:
        page = _fetch(land, robots, throttle, f"{doi} landing page")
        for url in landing_pdfs(page.decode("utf-8", "replace"), land) if page else []:
            got = attempt(url)
            if got:
                return got
    return None


def slug(text: str, limit: int = 90) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return s[:limit].rstrip("-") or "untitled"


def cmd_fetch(args: argparse.Namespace) -> int:
    wanted = [c.strip().upper() for c in (args.countries or "").split(",") if c.strip()]
    for c in wanted:
        if not name_for_iso3(c):
            print(f"error: unknown ISO3 country code: {c!r}", file=sys.stderr)
            return 2
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    have = {str(r["id"]): r for r in read_meta(meta_path) if (out / r["path"]).exists()}

    try:
        surveys = discover(args.since, args.until, delay=args.api_delay)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"error: Crossref discovery failed: {e}", file=sys.stderr)
        return 1
    by_country: dict[str, list[dict]] = {}
    for s in surveys:
        by_country.setdefault(s["country"], []).append(s)
    targets = [c for c in wanted if c in by_country] if wanted else sorted(by_country)
    for c in wanted:
        if c not in by_country:
            print(f"no Economic Survey listed for {c} in the window", file=sys.stderr)
    print(f"{len(surveys)} surveys for {len(by_country)} countries in the window; {len(targets)} selected")

    robots, throttle = Robots(), HostThrottle(args.delay)
    added = 0
    with meta_path.open("a") as meta_out:
        for iso3 in targets:
            print(f"== {iso3} ==")
            n = misses = 0
            for s in sorted(by_country[iso3], key=lambda s: s["date"], reverse=True):
                if n >= args.limit or misses >= MAX_MISSES:
                    break
                if s["doi"] in have:
                    continue
                got = find_pdf(s, robots, throttle, args.api_delay)
                if not got:
                    print(f"no PDF for {s['doi']} ({s['title']})", file=sys.stderr)
                    misses += 1
                    continue
                misses = 0
                body, src = got
                rel = f"files/oecd-{iso3}-{s['date'][:4]}-{slug(s['doi'])}.pdf"
                (out / rel).write_bytes(body)
                rec = {
                    "id": s["doi"], "path": rel, "title": s["title"], "docty": DOCTY, "country": iso3,
                    "date": s["date"], "url": s["url"], "source_url": src,
                    "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                }
                meta_out.write(json.dumps(rec) + "\n")
                meta_out.flush()
                have[rec["id"]] = rec
                n += 1
                added += 1
                print(f"[{iso3} {n}/{args.limit}] {rec['date']} | {s['title'][:80]}")
    print(f"done: {added} new documents, {len(have)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:oecd_surveys", f"id:oecd_surveys:{rec['id']}", f"doi:{rec['id']}",
            family_tag("oecd_surveys", rec.get("docty") or DOCTY)]
    tags += harvester_type_tags(rec.get("docty") or DOCTY, TYPE_METHOD)  # the title says "Economic Surveys"; we assign the type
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
    items, too_big = split_oversized(load_items(out, "oecd_surveys"), args.max_entry_mb * mb)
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
    f.add_argument("--countries", help="comma-separated ISO3 codes, e.g. COL,AUS,BGR (default: every country with a survey)")
    f.add_argument("--since", help="earliest publication date, YYYY-MM-DD")
    f.add_argument("--until", help="latest publication date, YYYY-MM-DD")
    f.add_argument("--limit", type=int, default=5, help="new documents per country (newest first)")
    f.add_argument("--delay", type=float, default=MIN_DELAY, help=f"seconds between requests to one oecd.org host (minimum {MIN_DELAY:g})")
    f.add_argument("--api-delay", type=float, default=1.0, help="seconds between Crossref/OpenAlex requests")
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
