"""
Harvest IMF country reports (Article IV, staff reports, selected issues) via Crossref.

IMF has no publications API, but every eLibrary item carries a DOI under prefix 10.5089 and
Crossref's REST API (official, keyless) lists them with title, date, series and the eLibrary
landing page. The PDF URL is not in Crossref; it is derived from the landing URL
(/view/journals/... -> /downloadpdf/journals/...), the same form OpenAlex reports as the
open-access PDF. Downloads honour robots.txt (and the eLibrary Crawl-delay: 5) and skip anything
that is not a PDF (e.g. a block page).

  uv run publicdocs-imf fetch  --out ./data/imf --countries BOL,USA,BRA,IND,SUR --since 2021-01-01
  uv run publicdocs-imf bundle --out ./data/imf
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

from ..countries import iso3_tags, name_for_iso3
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots

API = "https://api.crossref.org/works"
PREFIX = "10.5089"
SERIES = "IMF Staff Country Reports"
VIEW_RE = re.compile(r"/view/journals/(\d+)/(\d{4})/(\d+)/")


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
        "select": "DOI,title,issued,resource,container-title",
    }
    return json.loads(http_get(API + "?" + urllib.parse.urlencode(params), timeout=60))


def matches_country(title: str, country: str) -> bool:
    """Crossref's bibliographic query is fuzzy; keep titles that are the country or 'Country: ...'."""
    t = title.strip().lower()
    c = country.lower()
    return t == c or t.startswith(c + ":")


def doc_type(title: str) -> str:
    low = title.lower()
    if "selected issues" in low:
        return "Selected Issues"
    if "article iv" in low:
        return "Article IV"
    return "Country Report"


def landing_url(item: dict) -> str | None:
    url = ((item.get("resource") or {}).get("primary") or {}).get("URL")
    return url.split("?", 1)[0] if url else None


def pdf_url(landing: str | None) -> str | None:
    if not landing or "/view/journals/" not in landing:
        return None
    return landing.replace("/view/journals/", "/downloadpdf/journals/", 1)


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


def _fetch_pass(args, country, out, meta_out, seen, robots) -> int:
    added = scanned = offset = 0
    while added < args.limit:
        page = api_page(country, args.since, args.until, offset, args.page_size)
        time.sleep(args.delay)
        items = page["message"]["items"]
        total = page["message"]["total-results"]
        for it in items:
            title = (it.get("title") or [""])[0]
            doi = it.get("DOI", "")
            if added >= args.limit or not doi or doi in seen or not matches_country(title, country):
                continue
            land = landing_url(it)
            src = pdf_url(land)
            if not src:
                continue
            if not robots.allowed(src):
                print(f"skip (robots.txt): {src}", file=sys.stderr)
                continue
            try:
                body = http_get(src)
            except RuntimeError as e:
                print(f"skip {doi}: {e}", file=sys.stderr)
                continue
            time.sleep(args.download_delay)
            if not body.startswith(b"%PDF"):
                print(f"skip {doi}: not a PDF ({len(body)} bytes)", file=sys.stderr)
                continue
            rel = "files/imf-" + doi.replace("/", "_") + ".pdf"
            (out / rel).write_bytes(body)
            rec = {
                "id": doi, "path": rel, "title": title, "docty": doc_type(title), "country": country,
                "date": issued_date(it), "url": land, "source_url": src, "repnb": report_no(land),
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
    added = 0
    with meta_path.open("a") as meta_out:
        for country in names:
            print(f"== {country} ==")
            added += _fetch_pass(args, country, out, meta_out, seen, robots)
    print(f"done: {added} new documents, {len(seen)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:imf", f"id:imf:{rec['id']}", f"doi:{rec['id']}"]
    if rec.get("repnb"):
        tags.append(f"report-no:{rec['repnb']}")
    if rec.get("docty"):
        tags.append(f"docty:{rec['docty']}")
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


def main() -> int:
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
    f.add_argument("--download-delay", type=float, default=5.0, help="seconds between eLibrary downloads (its Crawl-delay)")
    b = sub.add_parser("bundle")
    b.add_argument("--out", required=True)
    b.add_argument("--max-mb", type=int, default=90)
    b.add_argument("--max-entry-mb", type=int, default=48)
    args = p.parse_args()
    return cmd_fetch(args) if args.cmd == "fetch" else cmd_bundle(args)


if __name__ == "__main__":
    sys.exit(main())
