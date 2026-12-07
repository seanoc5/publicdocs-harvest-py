"""
Harvest IMF country reports (Article IV, staff reports, selected issues).

IMF has no publications API. Discovery and metadata come from Crossref's REST API (official, keyless):
every eLibrary item has a DOI under prefix 10.5089 with title, date, series and a landing URL whose
``cid=`` is the number that ends the report's imf.org page URL. eLibrary itself answers 403, so PDFs come
from imf.org: the page URL (date path and slug are not derivable) is found with one Brave Search query
(``BRAVE_API_KEY``), the page is fetched, and its first /-/media/files/publications/cr/...pdf link is
downloaded. Without a key, or without a matching result, the record is skipped. robots.txt is honoured
and requests to imf.org are at least 2 s apart; anything that is not a PDF is skipped.

  uv run publicdocs-imf fetch  --out ./data/imf --countries BOL,USA,BRA,IND,SUR --since 2021-01-01
  uv run publicdocs-imf retype --out ./data/imf
  uv run publicdocs-imf bundle --out ./data/imf

``retype`` re-derives ``docty`` for records already in meta.jsonl from each DOI's Crossref title and subtitle
(a bare country title such as "Bolivia" hides "Article IV"); files are not touched.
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
import urllib.parse
from pathlib import Path

from ..countries import iso3_tags, name_for_iso3
from ..families import family_tag, harvester_type_tags
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots
from .brave import search as brave_search

API = "https://api.crossref.org/works"
PREFIX = "10.5089"
SERIES = "IMF Staff Country Reports"
VIEW_RE = re.compile(r"/view/journals/(\d+)/(\d{4})/(\d+)/")
PDF_HREF_RE = re.compile(r"""href=["'](/-/media/files/publications/cr/[^"']+?\.pdf)["']""", re.IGNORECASE)
MIN_DELAY = 2.0  # floor for seconds between imf.org requests


def api_page(country: str, since: str | None, until: str | None, offset: int, rows: int) -> dict:
    flt = [f"prefix:{PREFIX}", f"container-title:{SERIES}"]
    if since:
        flt.append(f"from-pub-date:{since}")
    if until:
        flt.append(f"until-pub-date:{until}")
    params = {
        "filter": ",".join(flt),
        "query.bibliographic": country,
        "rows": str(rows),
        "offset": str(offset),
        "select": "DOI,title,subtitle,issued,resource,container-title",
    }
    return json.loads(http_get(API + "?" + urllib.parse.urlencode(params), timeout=60))


def matches_country(title: str, country: str) -> bool:
    """Crossref's bibliographic query is fuzzy; keep titles that are the country or 'Country: ...'."""
    t = title.strip().lower()
    c = country.lower()
    return t == c or t.startswith(c + ":")


def full_title(item: dict) -> str:
    """Crossref splits an IMF title in two: ``title`` is the country ("Canada"), ``subtitle`` the document
    ("2025 Article IV Consultation-Press Release; and Staff Report"). Older records have it all in ``title``."""
    title = ((item.get("title") or [""])[0]).strip()
    sub = ((item.get("subtitle") or [""])[0]).strip()
    return f"{title}: {sub}" if title and sub else title or sub


TYPE_METHOD = "imf-title-v1"  # doc_type(): keyword match on the Crossref title/subtitle; fallback "Country Report"


def doc_type(title: str) -> str:
    low = title.lower()
    if "selected issues" in low:
        return "Selected Issues"
    if "article iv" in low:
        return "Article IV"
    return "Country Report"


def work_by_doi(doi: str) -> dict:
    return json.loads(http_get(f"{API}/{urllib.parse.quote(doi, safe='/')}", timeout=60))["message"]


def doc_type_of_work(work: dict) -> str:
    """Document type from every title-like Crossref field; the title alone is often just the country name."""
    texts = []
    for field in ("title", "subtitle", "short-title", "original-title"):
        texts.extend(t for t in (work.get(field) or []) if isinstance(t, str))
    return doc_type(" ".join(texts))


def landing_url(item: dict) -> str | None:
    url = ((item.get("resource") or {}).get("primary") or {}).get("URL")
    return url.split("?", 1)[0] if url else None


def cid(item: dict) -> str | None:
    """eLibrary content id: the ``cid=`` of Crossref's resource URL, the number ending the imf.org page URL."""
    url = ((item.get("resource") or {}).get("primary") or {}).get("URL") or ""
    vals = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("cid")
    m = re.match(r"\d+", vals[0]) if vals else None
    return m.group() if m else None


def find_page(country: str, content_id: str, key: str, api: str | None = None) -> str | None:
    """imf.org publication page for ``content_id`` via one Brave query; only a URL ending ``-<cid>`` counts."""
    kw = {"api": api} if api else {}
    hits = brave_search(f"site:imf.org/en/publications/cr {content_id} {country}", key, 10, [], **kw)
    for hit in hits:
        parts = urllib.parse.urlsplit(hit["url"])
        if (parts.netloc == "imf.org" or parts.netloc.endswith(".imf.org")) and "/en/publications/cr/" in parts.path \
                and parts.path.rstrip("/").endswith("-" + content_id):
            return hit["url"]
    return None


def pdf_href(html: str, page_url: str) -> str | None:
    """Absolute URL of the first /-/media/files/publications/cr/...pdf link on the page."""
    m = PDF_HREF_RE.search(html)
    return urllib.parse.urljoin(page_url, m.group(1)) if m else None


def report_no(landing: str | None) -> str | None:
    """IMF report number from the landing URL: .../journals/002/2021/180/... -> CR/21/180."""
    m = VIEW_RE.search(landing or "")
    return f"CR/{m.group(2)[2:]}/{int(m.group(3))}" if m and m.group(1) == "002" else None


def issued_date(item: dict) -> str:
    parts = ((item.get("issued") or {}).get("date-parts") or [[]])[0]
    return "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts))


def country_names(text: str | None) -> list[str]:
    names = []
    for code in [t.strip() for t in (text or "").split(",") if t.strip()]:
        name = name_for_iso3(code)
        if not name:
            raise ValueError(f"unknown ISO3 country code: {code!r}")
        if name not in names:
            names.append(name)
    return names


def _fetch_pass(args, country, out, meta_out, seen, robots, key) -> int:
    delay = max(args.download_delay, MIN_DELAY)
    added = scanned = offset = 0
    while added < args.limit:
        page = api_page(country, args.since, args.until, offset, args.page_size)
        time.sleep(args.delay)
        items = page["message"]["items"]
        total = page["message"]["total-results"]
        for it in items:
            title = full_title(it)
            doi = it.get("DOI", "")
            if added >= args.limit or not doi or doi in seen or not matches_country(title, country):
                continue
            land = landing_url(it)
            content_id = cid(it)
            if not content_id:
                print(f"skip {doi}: no cid in Crossref URL", file=sys.stderr)
                continue
            if not key:
                print(f"skip {doi}: BRAVE_API_KEY not set, cannot find the imf.org page", file=sys.stderr)
                continue
            try:
                page = find_page(country, content_id, key, args.brave_api)
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
                print(f"skip {doi}: Brave search failed ({e})", file=sys.stderr)
                continue
            finally:
                time.sleep(args.delay)
            if not page:
                print(f"skip {doi}: no imf.org page ending -{content_id} in Brave results", file=sys.stderr)
                continue
            if not robots.allowed(page):
                print(f"skip (robots.txt): {page}", file=sys.stderr)
                continue
            try:
                html = http_get(page).decode("utf-8", "replace")
            except RuntimeError as e:
                print(f"skip {doi}: {e}", file=sys.stderr)
                continue
            finally:
                time.sleep(delay)
            src = pdf_href(html, page)
            if not src:
                print(f"skip {doi}: no publications PDF link on {page}", file=sys.stderr)
                continue
            if not robots.allowed(src):
                print(f"skip (robots.txt): {src}", file=sys.stderr)
                continue
            try:
                body = http_get(src)
            except RuntimeError as e:
                print(f"skip {doi}: {e}", file=sys.stderr)
                continue
            finally:
                time.sleep(delay)
            if not body.startswith(b"%PDF"):
                print(f"skip {doi}: not a PDF ({len(body)} bytes)", file=sys.stderr)
                continue
            rel = "files/imf-" + doi.replace("/", "_") + ".pdf"
            (out / rel).write_bytes(body)
            rec = {
                "id": doi, "path": rel, "title": title, "docty": doc_type(title), "country": country,
                "date": issued_date(it), "url": land, "page_url": page, "source_url": src, "repnb": report_no(land),
                "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
            }
            meta_out.write(json.dumps(rec) + "\n")
            meta_out.flush()
            seen[doi] = rec
            added += 1
            print(f"[{added}/{args.limit}] {rec['date']} {rec['docty']} | {country} | {title[:80]}")
        scanned += len(items)
        offset += args.page_size
        if not items or scanned >= total:
            break
    return added


def cmd_fetch(args: argparse.Namespace) -> int:
    try:
        names = country_names(args.countries)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not names:
        print("error: --countries is required (e.g. BOL,USA,BRA)", file=sys.stderr)
        return 2
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    seen = {str(r["id"]): r for r in read_meta(meta_path)}
    robots = Robots()
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        print("warning: BRAVE_API_KEY not set; every report will be skipped (page lookup needs Brave)", file=sys.stderr)
    added = 0
    with meta_path.open("a") as meta_out:
        for country in names:
            print(f"== {country} ==")
            added += _fetch_pass(args, country, out, meta_out, seen, robots, key)
    print(f"done: {added} new documents, {len(seen)} total in {meta_path}")
    return 0


def cmd_retype(args: argparse.Namespace) -> int:
    meta_path = Path(args.out) / "meta.jsonl"
    recs = read_meta(meta_path)
    changed = failed = 0
    for i, rec in enumerate(recs):
        if i:
            time.sleep(args.delay)
        try:
            new = doc_type_of_work(work_by_doi(str(rec["id"])))
        except (RuntimeError, urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError) as e:
            print(f"keep {rec['id']}: Crossref lookup failed ({e})", file=sys.stderr)
            failed += 1
            continue
        if new != rec.get("docty") and new != "Country Report":  # never downgrade to the fallback
            print(f"{rec['id']}: {rec.get('docty')} -> {new} | {rec.get('title', '')[:60]}")
            rec["docty"] = new
            changed += 1
    if changed and not args.dry_run:
        tmp = meta_path.with_name(meta_path.name + ".tmp")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in recs))
        os.replace(tmp, meta_path)
    verb = "would change" if args.dry_run else "changed"
    print(f"done: {verb} {changed} of {len(recs)} records, {failed} lookups failed")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:imf", f"id:imf:{rec['id']}", f"doi:{rec['id']}"]
    if rec.get("repnb"):
        tags.append(f"report-no:{rec['repnb']}")
    tags.extend(harvester_type_tags(rec.get("docty"), TYPE_METHOD))  # inferred from Crossref titles, not IMF metadata
    tags.append(family_tag("imf", rec.get("docty")))
    if rec.get("country"):
        tags.append(f"country:{rec['country']}")
        tags.extend(iso3_tags(rec["country"]))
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
    items, too_big = split_oversized(load_items(out, "imf"), args.max_entry_mb * mb)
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


# How `publicdocs-load` runs this source (see worldbank.LOAD). IMF queries are per country, so a country list is required.
LOAD = {"args": ["countries", "since", "until", "limit", "delay"], "needs_countries": True}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True)
    f.add_argument("--countries", help="comma-separated ISO3 codes, e.g. BOL,USA,BRA (required)")
    f.add_argument("--limit", type=int, default=50, help="new documents to download per country")
    f.add_argument("--since", help="earliest publication date, YYYY-MM-DD")
    f.add_argument("--until", help="latest publication date, YYYY-MM-DD")
    f.add_argument("--page-size", type=int, default=50)
    f.add_argument("--delay", type=float, default=1.0, help="seconds between Crossref requests")
    f.add_argument("--download-delay", type=float, default=MIN_DELAY, help="seconds between imf.org requests (at least 2)")
    f.add_argument("--brave-api", default=None, help=argparse.SUPPRESS)
    r = sub.add_parser("retype", help="re-derive docty of existing records from Crossref title/subtitle")
    r.add_argument("--out", required=True)
    r.add_argument("--delay", type=float, default=1.0, help="seconds between Crossref requests")
    r.add_argument("--dry-run", action="store_true", help="print changes without rewriting meta.jsonl")
    b = sub.add_parser("bundle")
    b.add_argument("--out", required=True)
    b.add_argument("--max-mb", type=int, default=90)
    b.add_argument("--max-entry-mb", type=int, default=48)
    args = p.parse_args(argv)
    return {"fetch": cmd_fetch, "retype": cmd_retype}.get(args.cmd, cmd_bundle)(args)


if __name__ == "__main__":
    sys.exit(main())
