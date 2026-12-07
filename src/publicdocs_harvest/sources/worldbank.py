"""
Harvest World Bank Documents & Reports (policy, country and research documents) and
package them as bundle zips with a manifest.jsonl.

Two subcommands:

  fetch   query the public WDS search API (no key) per topic, keep the policy-ish
          document types, download each PDF (or the plain-text rendition when there is
          no PDF, or the "PDF" is not a PDF; those records get "fallback": "txt") and
          append one metadata line per document to <out>/meta.jsonl.
          Resumable: documents already in meta.jsonl with a file on disk are skipped.

  bundle  write <out>/bundles/part-NNN.zip files (each under --max-mb) holding the
          downloaded files plus a manifest.jsonl (path, sha256, provenance, tags) in the
          bundle-manifest format (see docs/manifest.md), e.g. for corpusminder's POST /api/corpus.

Tags carry the facets the "weight of discussion" counts need: source, document type,
country/region, year, the topic query that found it, the WDS id and the landing URL.

Run with uv (stdlib only):
  uv run publicdocs-worldbank fetch  --out ./data/worldbank --limit 200
  uv run publicdocs-worldbank bundle --out ./data/worldbank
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
from ..families import family_tag, publisher_type_tags
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots

API = "https://search.worldbank.org/api/v3/wds"
FIELDS = "id,display_title,docty,count,docdt,pdfurl,txturl,url,repnb,majdocty,lang"

# Topic queries derived from fand-guide's balance-sheet vocabulary (CW = PA + NC + RW,
# RW = HR + SI, SI = SR - DM, cross-border claims) plus the policy debates around them.
DEFAULT_TOPICS = [
    "wealth accounting",
    "Changing Wealth of Nations",
    "natural capital",
    "natural resource rents",
    "human capital",
    "institutions governance",
    "property rights land tenure",
    "infrastructure maintenance",
    "public investment management",
    "public debt sustainability",
    "external debt",
    "sovereign wealth fund",
    "fiscal sustainability",
    "social capital trust",
]

# Policy, country and research documents; project paperwork (PIDs, PADs, safeguards,
# procurement) is deliberately left out.
DEFAULT_DOC_TYPES = [
    "Country Economic Memorandum",
    "Systematic Country Diagnostic",
    "Policy Note",
    "Brief",
    "Public Expenditure Review",
    "Poverty Assessment",
    "Country Climate and Development Report",
    "Economic Updates and Modeling",
    "Policy Research Working Paper",
    "Working Paper",
    "Publication",
    "Report",
]

# --preset country-reports: analytical country documents only (no procurement or safeguard
# paperwork). Names as in the API's docty facet.
PRESETS = {
    "country-reports": [
        "Country Economic Memorandum",
        "Systematic Country Diagnostic",
        "Country Partnership Framework",
        "Public Expenditure Review",
        "Poverty Assessment",
        "Country Climate and Development Report",
        "Policy Note",
        "Economic Updates and Modeling",
    ],
}


def api_page(topic: str | None, doc_types: list[str], offset: int, rows: int, since: str | None,
             until: str | None = None, country: str | None = None, lang: str | None = "English") -> dict:
    params = {
        "format": "json",
        "docty_exact": "^".join(doc_types),
        "srt": "docdt",
        "order": "desc",
        "fl": FIELDS,
        "rows": str(rows),
        "os": str(offset),
    }
    if topic:  # no qterm = every document matching the other filters
        params["qterm"] = topic
    if lang:
        params["lang_exact"] = lang
    # The API treats a lone strdate as "that calendar year only", which made newest-first runs
    # return December of the --since year. Always send an end date.
    if since:
        params["strdate"] = since
    if since or until:
        params["enddate"] = until or time.strftime("%Y-%m-%d")
    if country:
        params["count_exact"] = country
    url = API + "?" + urllib.parse.urlencode(params, safe="^")
    return json.loads(http_get(url, timeout=60))


def docs_of(page: dict) -> list[dict]:
    docs = page.get("documents", {})
    return [v for k, v in docs.items() if k != "facets" and isinstance(v, dict)]


def slug(text: str, limit: int = 90) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return s[:limit].rstrip("-") or "untitled"


def https(url: str | None) -> str | None:
    if not url:
        return None
    return "https://" + url[len("http://"):] if url.startswith("http://") else url


def split_csv(text: str | None, default: list[str]) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()] if text else list(default)


def _download(doc_id: str, src: str, ext: str, robots, delay: float):
    """Fetch one rendition; returns (body, url, ext), or None (reason printed) when unusable."""
    if not robots.allowed(src):
        print(f"skip (robots.txt): {src}", file=sys.stderr)
        return None
    try:
        body = http_get(src)
    except RuntimeError as e:
        print(f"skip {doc_id}: {e}", file=sys.stderr)
        return None
    time.sleep(delay)
    if ext == ".pdf" and not body.startswith(b"%PDF"):
        print(f"skip {doc_id}: not a PDF ({len(body)} bytes)", file=sys.stderr)
        return None
    return body, src, ext


# Parts and notices that are not a report in their own right (--preset only; --keep-parts keeps them).
PART_RE = re.compile(r"Information Notice|Annex\s*\d|Concept Note|Aide Memoire", re.IGNORECASE)


def title_stem(title: str) -> str:
    """Report identity: the title before ' : ' (an annex/part suffix), lower-cased, spaces collapsed."""
    return " ".join(title.split(" : ")[0].lower().split())


def report_key(country, title: str, date) -> tuple:
    """Report identity within a country: title stem plus document date (YYYY-MM-DD).

    The stem alone would merge editions of a series (e.g. successive Economic Updates);
    parts of one report share a date.
    """
    return (country, title_stem(title), (date or "")[:10])


def _get_doc(d: dict, robots, delay: float):
    """Download one document (PDF, else text rendition); (id, title, body, src, ext, fallback) or None."""
    doc_id = str(d.get("id", "")).strip()
    pdf, txt = https(d.get("pdfurl")), https(d.get("txturl"))
    title = (d.get("display_title") or "").strip()
    got = _download(doc_id, pdf, ".pdf", robots, delay) if pdf else None
    fallback = None
    if got is None and txt:
        # No PDF, or the "PDF" was an HTML error page: take the text rendition.
        got = _download(doc_id, txt, ".txt", robots, delay)
        fallback = "txt" if pdf and got else None
    if got is None:
        return None
    body, src, ext = got
    return doc_id, title, body, src, ext, fallback


def _fetch_pass(args, topics, doc_types, country, out, meta_out, seen, robots, taken) -> int:
    """One query pass (optionally restricted to one country); returns documents added."""
    # Round-robin over topics, a page at a time, so a small --limit still spans every topic.
    # A None topic is the no-topic query (newest documents of any subject).
    offsets = {t: 0 for t in topics}
    exhausted: set[str] = set()
    added = 0
    while added < args.limit and len(exhausted) < len(topics):
        for topic in topics:
            if topic in exhausted or added >= args.limit:
                continue
            page = api_page(topic, doc_types, offsets[topic], args.page_size, args.since, args.until, country,
                            args.lang_filter)
            time.sleep(args.delay)
            batch = docs_of(page)
            offsets[topic] += args.page_size
            if not batch or offsets[topic] >= int(page.get("total", 0)):
                exhausted.add(topic)
            # Pick this page's documents. With --preset, drop parts/notices and documents whose
            # report (title stem + date) was already taken for the country; hits sharing a stem on
            # this page compete and the largest file wins.
            groups: dict[tuple, list[dict]] = {}
            for d in batch:
                doc_id = str(d.get("id", "")).strip()
                if not doc_id or doc_id in seen:
                    continue
                title = (d.get("display_title") or "").strip()
                if args.preset and not args.keep_parts and PART_RE.search(title):
                    print(f"skip {doc_id}: part/notice", file=sys.stderr)
                    continue
                key = (report_key(d.get("count"), title, d.get("docdt"))
                       if args.preset and title_stem(title) else (None, doc_id, ""))
                if key in taken:
                    print(f"skip {doc_id}: same report as {taken[key]}", file=sys.stderr)
                    continue
                groups.setdefault(key, []).append(d)
            for key, docs in groups.items():
                if added >= args.limit:
                    break
                tries = [(d, _get_doc(d, robots, args.delay)) for d in docs]
                tries = [(d, g) for d, g in tries if g]
                if not tries:
                    continue
                d, (doc_id, title, body, src, ext, fallback) = max(tries, key=lambda t: len(t[1][2]))
                for other, _g in tries:
                    if other is not d:
                        print(f"skip {other.get('id')}: same report as {doc_id}", file=sys.stderr)
                rel = f"files/wb-{doc_id}-{slug(title)}{ext}"
                (out / rel).write_bytes(body)
                rec = {
                    "id": doc_id,
                    "path": rel,
                    "title": title,
                    "docty": d.get("docty"),
                    "country": d.get("count"),
                    "date": (d.get("docdt") or "")[:10],
                    "topic": topic or "",
                    "lang": d.get("lang"),
                    "url": https(d.get("url")),
                    "source_url": src,
                    "repnb": d.get("repnb"),
                    "bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                }
                if fallback:
                    rec["fallback"] = fallback
                meta_out.write(json.dumps(rec) + "\n")
                meta_out.flush()
                seen[doc_id] = rec
                if args.preset and key[1] != doc_id:
                    taken[key] = doc_id
                added += 1
                print(f"[{added}/{args.limit}] {rec['date']} {rec['docty']} | {rec['country']} | {title[:80]}")
    return added


def country_names(text: str | None) -> list[str]:
    """ISO3 codes (comma-separated) -> WDS country names; ValueError on an unknown code."""
    names = []
    for code in split_csv(text, []):
        name = name_for_iso3(code)
        if not name:
            raise ValueError(f"unknown ISO3 country code: {code!r}")
        if name not in names:
            names.append(name)
    return names


def cmd_fetch(args: argparse.Namespace) -> int:
    if args.list_doc_types:
        print("\n".join(PRESETS[args.preset] if args.preset else DEFAULT_DOC_TYPES))
        return 0
    if not args.out:
        print("error: --out is required", file=sys.stderr)
        return 2
    try:
        names = country_names(args.countries)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    out = Path(args.out)
    files_dir = out / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    seen = {str(r["id"]): r for r in read_meta(meta_path)}
    if args.topics is not None and not args.topics.strip():
        topics = [None]  # --topics "": drop the topic query entirely
    else:
        topics = split_csv(args.topics, DEFAULT_TOPICS)
    preset = PRESETS[args.preset] if args.preset else DEFAULT_DOC_TYPES
    doc_types = split_csv(args.doc_types, preset)
    args.lang_filter = None if args.lang.strip().lower() == "any" else args.lang.strip()

    robots = Robots()
    added = 0
    # (country, title stem, date) -> id of the report already held (meta.jsonl or this run); --preset only.
    taken: dict[tuple, str] = {}
    if args.preset:
        for rid, r in seen.items():
            if r.get("title") and title_stem(r["title"]):
                taken.setdefault(report_key(r.get("country"), r["title"], r.get("date")), rid)
    with meta_path.open("a") as meta_out:
        # --limit applies per country; without --countries there is one unfiltered pass.
        for country in names or [None]:
            if country:
                print(f"== {country} ==")
            added += _fetch_pass(args, topics, doc_types, country, out, meta_out, seen, robots, taken)
    print(f"done: {added} new documents, {len(seen)} total in {meta_path}")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    tags = ["source:worldbank", f"id:worldbank:{rec['id']}", f"wb-id:{rec['id']}"]
    if rec.get("topic"):
        tags.append(f"topic:{rec['topic']}")
    if rec.get("lang"):
        tags.append(f"lang:{rec['lang']}")
    tags.extend(publisher_type_tags(rec.get("docty")))  # WDS ``docty`` is the World Bank's own field
    tags.append(family_tag("worldbank", rec.get("docty")))
    if rec.get("country"):
        tags.append(f"country:{rec['country']}")
        tags.extend(iso3_tags(rec["country"]))
    if rec.get("date"):
        tags.append(f"year:{rec['date'][:4]}")
    if rec.get("url"):
        tags.append(f"url:{rec['url']}")
    # Older corpusminder servers ignore `title` (unknown manifest fields pass through).
    title = " ".join((rec.get("title") or "").split())
    return {"path": zip_path, "title": title, "sha256": rec["sha256"], "provenance": "third-party", "tags": tags}


def cmd_bundle(args: argparse.Namespace) -> int:
    from ..bundle import plan_parts, split_oversized, write_zip  # lazy: sources/__init__ imports this module
    from ..items import load_items

    out = Path(args.out)
    mb = 1024 * 1024
    # corpusminder caps each archive entry at 50MB by default (corpus-intake.max-file-size-bytes).
    items, too_big = split_oversized(load_items(out, "worldbank"), args.max_entry_mb * mb)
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


# How `publicdocs-load` runs this source: which loader options its fetch takes, plus fixed extra flags.
LOAD = {"args": ["countries", "since", "until", "limit", "delay"], "extra": ["--preset", "country-reports"]}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", help="output folder (required unless --list-doc-types)")
    f.add_argument("--limit", type=int, default=200, help="new documents to download this run")
    f.add_argument("--topics", help="comma-separated topic queries (default: built-in list; "
                   '"" = no topic query, newest documents of any subject)')
    f.add_argument("--doc-types", help="comma-separated document types (default: built-in list)")
    f.add_argument("--preset", choices=sorted(PRESETS),
                   help="document-type preset (country-reports: CEM, SCD, CPF, PER, poverty, CCDR, policy notes, "
                   "economic updates); --doc-types overrides it")
    f.add_argument("--keep-parts", action="store_true",
                   help="with --preset, keep information notices, annexes, concept notes and aide-memoires")
    f.add_argument("--lang", default="English", help='document language (default: English; "any" keeps all)')
    f.add_argument("--list-doc-types", action="store_true", help="print the document types (of --preset) and exit")
    f.add_argument("--since", help="earliest document date, YYYY-MM-DD")
    f.add_argument("--until", help="latest document date, YYYY-MM-DD")
    f.add_argument("--countries", help="comma-separated ISO3 codes, e.g. BOL,USA,BRA; one query per country, "
                   "so --limit applies per country (default: no country filter)")
    f.add_argument("--page-size", type=int, default=10)
    f.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    b = sub.add_parser("bundle")
    b.add_argument("--out", required=True)
    b.add_argument("--max-mb", type=int, default=90, help="per-zip cap (server per-file upload cap is 100MB)")
    b.add_argument("--max-entry-mb", type=int, default=48, help="skip single files above this (server entry cap is 50MB)")
    args = p.parse_args(argv)
    return cmd_fetch(args) if args.cmd == "fetch" else cmd_bundle(args)


if __name__ == "__main__":
    sys.exit(main())
