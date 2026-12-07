"""
Harvest each country's UN Sustainable Development Cooperation Framework (UNSDCF) and Common Country
Analysis (CCA) from the UN country-team websites (<country>.un.org), and package them as bundle zips
with a manifest.jsonl.

The sites are Drupal and have no documents API, so this reads each site's public publications search
(HTML) and the detail page of each hit. robots.txt is checked before every request, requests to one host
are at least 5 s apart, and the project User-Agent is used. A site that blocks us (403, bot wall) is
skipped, never worked around. Only hosts listed in HOSTS are visited (``<country>.un.org`` naming is not
universal, so a host is added only after checking that it answers).

The search is not relevance-ranked (page 0 is simply the newest items), so each term is searched on
pages 0-2 and every card is classified by its title: frameworks and country analyses are kept;
evaluations, progress/annual reports, guides, summaries and annexes are rejected.

Three subcommands:

  scan    listing-only coverage check: per country (ISO3), search and classify as fetch does, but open no
          detail page and download nothing; prints, per country, the frameworks and analyses inside
          --since/--until and a summary of how many countries have at least one. Hosts are scanned in
          parallel (--workers, default 4); requests to any one host stay 5 s apart, but the sites share a
          firewall that bans an IP by its total rate (seen at 18 workers), so keep --workers low.

  fetch   per country (ISO3): search, classify by title, keep hits inside --since/--until (newest
          first), open each detail page for its /download/<fid>/<nid> link and download the PDF
          (--limit per country; a body that is not a PDF, or a detail page without a download link, is
          skipped and logged) and append one metadata line per document to <out>/meta.jsonl.
          Resumable: documents already in meta.jsonl with a file on disk are skipped.

  bundle  write <out>/bundles/part-NNN.zip files (each under --max-mb) holding the downloaded
          files plus a manifest.jsonl (see docs/manifest.md).

Run with uv (stdlib only):
  uv run publicdocs-un-country-teams scan   --since 2021-01-01
  uv run publicdocs-un-country-teams fetch  --out ./data/un_country_teams --countries KEN,GTM,SEN --since 2021-01-01 --limit 2
  uv run publicdocs-un-country-teams bundle --out ./data/un_country_teams
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import unicodedata
import urllib.parse
from datetime import date
from pathlib import Path

from ..families import family_tag, harvester_type_tags
from ..http import get as http_get
from ..meta import read_meta
from ..robots import Robots

MIN_DELAY = 5.0  # seconds between requests to one host
PAGE_SIZE = 12  # cards per search page; a shorter page is the last one
LISTING_PAGES = 3  # pages 0-2 (results are not ranked: real documents often sit on page 1)
TYPE_METHOD = "un-country-teams-title-v1"  # type = title classification (see classify_title)

FRAMEWORK = "UN Sustainable Development Cooperation Framework"
CCA = "Common Country Analysis"

# ISO3 -> (host, listing language). The 36 sites sampled in issue #50 plus 82 more found in issue #54;
# each answered one listing request with cards, none had a bot wall. Probed but left out: 403 (brasil,
# equatorialguinea, guineabissau, caboverde; they came last in the probe, when our IP was probably being
# banned by the shared UN firewall, so re-check them from a clean IP; never worked around), 404 on the en/es/fr listings (angola,
# mozambique: probably Portuguese-only, no pt search terms yet) and no answer (fiji and other Pacific, kosovo,
# qatar, oman, nicaragua, centrafrique, saotome).
HOSTS: dict[str, tuple[str, str]] = {
    "ALB": ("albania.un.org", "en"), "BGD": ("bangladesh.un.org", "en"), "EGY": ("egypt.un.org", "en"),
    "ETH": ("ethiopia.un.org", "en"), "GEO": ("georgia.un.org", "en"), "GHA": ("ghana.un.org", "en"),
    "IDN": ("indonesia.un.org", "en"), "JOR": ("jordan.un.org", "en"), "KEN": ("kenya.un.org", "en"),
    "KGZ": ("kyrgyzstan.un.org", "en"), "KHM": ("cambodia.un.org", "en"), "MDA": ("moldova.un.org", "en"),
    "NGA": ("nigeria.un.org", "en"), "NPL": ("nepal.un.org", "en"), "PAK": ("pakistan.un.org", "en"),
    "PHL": ("philippines.un.org", "en"), "RWA": ("rwanda.un.org", "en"), "TZA": ("tanzania.un.org", "en"),
    "UGA": ("uganda.un.org", "en"), "VNM": ("vietnam.un.org", "en"), "ZMB": ("zambia.un.org", "en"),
    "AFG": ("afghanistan.un.org", "en"), "ARE": ("uae.un.org", "en"), "ARM": ("armenia.un.org", "en"),
    "AZE": ("azerbaijan.un.org", "en"), "BHR": ("bahrain.un.org", "en"), "BIH": ("bih.un.org", "en"),
    "BLR": ("belarus.un.org", "en"), "BLZ": ("belize.un.org", "en"), "BTN": ("bhutan.un.org", "en"),
    "BWA": ("botswana.un.org", "en"), "CHN": ("china.un.org", "en"), "ERI": ("eritrea.un.org", "en"),
    "GMB": ("gambia.un.org", "en"), "GUY": ("guyana.un.org", "en"), "IND": ("india.un.org", "en"),
    "IRN": ("iran.un.org", "en"), "IRQ": ("iraq.un.org", "en"), "JAM": ("jamaica.un.org", "en"),
    "KAZ": ("kazakhstan.un.org", "en"), "KWT": ("kuwait.un.org", "en"), "LAO": ("laopdr.un.org", "en"),
    "LBN": ("lebanon.un.org", "en"), "LBR": ("liberia.un.org", "en"), "LBY": ("libya.un.org", "en"),
    "LKA": ("srilanka.un.org", "en"), "LSO": ("lesotho.un.org", "en"), "MDV": ("maldives.un.org", "en"),
    "MKD": ("northmacedonia.un.org", "en"), "MMR": ("myanmar.un.org", "en"),
    "MNE": ("montenegro.un.org", "en"), "MNG": ("mongolia.un.org", "en"), "MUS": ("mauritius.un.org", "en"),
    "MWI": ("malawi.un.org", "en"), "MYS": ("malaysia.un.org", "en"), "NAM": ("namibia.un.org", "en"),
    "PNG": ("papuanewguinea.un.org", "en"), "PRK": ("dprk.un.org", "en"), "PSE": ("palestine.un.org", "en"),
    "SAU": ("saudiarabia.un.org", "en"), "SDN": ("sudan.un.org", "en"), "SLE": ("sierraleone.un.org", "en"),
    "SOM": ("somalia.un.org", "en"), "SRB": ("serbia.un.org", "en"), "SSD": ("southsudan.un.org", "en"),
    "SUR": ("suriname.un.org", "en"), "SWZ": ("eswatini.un.org", "en"), "SYR": ("syria.un.org", "en"),
    "THA": ("thailand.un.org", "en"), "TJK": ("tajikistan.un.org", "en"),
    "TKM": ("turkmenistan.un.org", "en"), "TLS": ("timorleste.un.org", "en"),
    "TUR": ("turkiye.un.org", "en"), "UKR": ("ukraine.un.org", "en"), "UZB": ("uzbekistan.un.org", "en"),
    "WSM": ("samoa.un.org", "en"), "YEM": ("yemen.un.org", "en"), "ZAF": ("southafrica.un.org", "en"),
    "ZWE": ("zimbabwe.un.org", "en"),
    "BOL": ("bolivia.un.org", "es"), "COL": ("colombia.un.org", "es"), "ECU": ("ecuador.un.org", "es"),
    "GTM": ("guatemala.un.org", "es"), "HND": ("honduras.un.org", "es"), "PER": ("peru.un.org", "es"),
    "PRY": ("paraguay.un.org", "es"), "ARG": ("argentina.un.org", "es"), "CHL": ("chile.un.org", "es"),
    "CRI": ("costarica.un.org", "es"), "CUB": ("cuba.un.org", "es"),
    "DOM": ("dominicanrepublic.un.org", "es"), "MEX": ("mexico.un.org", "es"),
    "PAN": ("panama.un.org", "es"), "SLV": ("elsalvador.un.org", "es"), "URY": ("uruguay.un.org", "es"),
    "VEN": ("venezuela.un.org", "es"),
    "BFA": ("burkinafaso.un.org", "fr"), "CMR": ("cameroon.un.org", "fr"), "HTI": ("haiti.un.org", "fr"),
    "MAR": ("morocco.un.org", "fr"), "MDG": ("madagascar.un.org", "fr"), "MLI": ("mali.un.org", "fr"),
    "NER": ("niger.un.org", "fr"), "SEN": ("senegal.un.org", "fr"), "BDI": ("burundi.un.org", "fr"),
    "BEN": ("benin.un.org", "fr"), "CIV": ("cotedivoire.un.org", "fr"), "COD": ("drcongo.un.org", "fr"),
    "COG": ("congo.un.org", "fr"), "COM": ("comoros.un.org", "fr"), "DJI": ("djibouti.un.org", "fr"),
    "DZA": ("algeria.un.org", "fr"), "GAB": ("gabon.un.org", "fr"), "GIN": ("guinea.un.org", "fr"),
    "MRT": ("mauritania.un.org", "fr"), "TCD": ("chad.un.org", "fr"), "TGO": ("togo.un.org", "fr"),
    "TUN": ("tunisia.un.org", "fr"),
}

# Search terms per language (the site search is full-text, so one term per title family).
TERMS: dict[str, list[str]] = {
    "en": ["Cooperation Framework", "Country Analysis", "Common Country Assessment"],
    "es": ["Marco de Cooperación", "Análisis Común de País"],
    "fr": ["Cadre de coopération", "Bilan commun de pays", "Analyse commune de pays"],
}

_MONTHS = {
    # en
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    # es (accents stripped)
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
    # fr (accents stripped)
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
}


def _plain(text: str) -> str:
    """Lower-case, accents stripped, apostrophes and punctuation to spaces: the form titles are matched in."""
    s = unicodedata.normalize("NFKD", text)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_date(text: str) -> str:
    """'09 December 2025', '08 abril 2024', '09 août 2023' -> ISO date; "" when it is none of those."""
    m = re.match(r"\s*(\d{1,2})\s+([^\W\d_]+)\s+(\d{4})\s*$", text)
    month = _MONTHS.get(_plain(m.group(2))) if m else None
    if not m or not month:
        return ""
    try:
        return date(int(m.group(3)), month, int(m.group(1))).isoformat()
    except ValueError:
        return ""


# Titles that are about a framework or analysis but are not one: evaluations, progress/annual/monthly
# reports, guides, summaries, annexes, work plans. Checked before the accept patterns.
_REJECT = re.compile(
    r"\b(evaluations?|evaluaciones|evaluacion|evaluee|progress|annual|monthly|mid year|results? report|"
    r"report on results|guides?|guia|guidance|summary|summaries|executive summary|resumen|resume|synthese|"
    r"annex|annexe|anexo|work ?plan|plan de trabajo|plan de travail|brochure|folleto|newsletter|"
    r"brief|at a glance|overview|factsheets?|fact sheets?|highlights?|infographics?|presentation|"
    r"reporte|informe (anual|de progreso|de resultados|de avance)|rapport (annuel|d avancement|sur les resultats|de resultats)|"
    r"avance|avancement|rapport d etape|lessons learned)\b"
)
_FRAMEWORK = re.compile(
    r"\b(cooperation framework|marco de cooperacion|cadre de cooperation|unsdcf)\b"
)
_CCA = re.compile(
    r"\b(common country (analysis|assessment)|country analysis|analisis comun de pais(es)?|"
    r"bilan commun de pays|analyse commune (de )?pays|cca)\b"
)


def classify_title(title: str) -> str | None:
    """FRAMEWORK, CCA, or None for anything else (evaluations, progress/annual reports, guides, summaries,
    annexes and unrelated documents). Matching is on accent-stripped, lower-cased words in en/es/fr."""
    t = _plain(title)
    if _REJECT.search(t):
        return None
    if _FRAMEWORK.search(t):
        return FRAMEWORK
    if _CCA.search(t):
        return CCA
    return None


def listing_url(host: str, lang: str, term: str, page: int = 0) -> str:
    q = urllib.parse.urlencode({"search_api_fulltext": term, "page": page})
    return f"https://{host}/{lang}/resources/publications?{q}"


def parse_listing(page_html: str, host: str) -> list[dict]:
    """Cards of one search page: ``nid``, ``url`` (detail page), ``title``, ``date`` (ISO or ""), page order."""
    cards = []
    for block in re.split(r'(?=<div class="[^"]*\bviews-row\b[^"]*">)', page_html)[1:]:
        m = re.search(r'href="(/(?:en|es|fr)/(\d+)-[^"]*)"', block)
        t = re.search(r'<div class="font-bold">(.*?)</div>', block, re.DOTALL)
        if not m or not t:
            continue
        d = re.search(r'text-gray-500 text-xs">([^<]*)<', block)
        cards.append({
            "nid": m.group(2),
            "url": f"https://{host}{html.unescape(m.group(1))}",
            "title": _text(t.group(1)),
            "date": parse_date(d.group(1)) if d else "",
        })
    return cards


def parse_detail(page_html: str, host: str) -> dict:
    """``title`` and ``downloads`` ((absolute /download/ URL, language label) pairs, page order) of a detail page."""
    t = re.search(r'<h1[^>]*>(.*?)</h1>', page_html, re.DOTALL)
    downloads: list[tuple[str, str]] = []
    for href, label in re.findall(r'<a href="(/\w\w/download/\d+/\d+)"[^>]*>\s*<div[^>]*>\s*<div>(.*?)</div>', page_html, re.DOTALL):
        url = f"https://{host}{href}"
        if url not in [u for u, _ in downloads]:
            downloads.append((url, _text(label)))
    return {"title": _text(t.group(1)) if t else "", "downloads": downloads}


def pick_download(downloads: list[tuple[str, str]], lang: str) -> str | None:
    """The download link in the site's own language, else the first one (None when the page has none)."""
    for url, _ in downloads:
        if f"/{lang}/download/" in url:
            return url
    return downloads[0][0] if downloads else None


def slug(text: str, limit: int = 70) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", _plain(text)).strip("-")
    return s[:limit].rstrip("-") or "untitled"


class Throttle:
    """At least ``delay`` seconds between consecutive requests to the same host."""

    def __init__(self, delay: float):
        self.delay = max(delay, MIN_DELAY)
        self.last: dict[str, float] = {}

    def wait(self, url: str) -> None:
        host = urllib.parse.urlsplit(url).netloc
        gap = self.delay - (time.monotonic() - self.last.get(host, -1e9))
        if gap > 0:
            time.sleep(gap)
        self.last[host] = time.monotonic()


def _get(url: str, robots, throttle: Throttle, timeout: int = 60) -> bytes | None:
    """GET after the robots.txt check and the per-host delay; None (logged) when disallowed or failing.
    A 403 or other error is a skip, never retried by other means. Redirects (the /download/ link goes to
    /sites/default/files/*.pdf on the same host) are followed by the shared client."""
    if not robots.allowed(url):
        print(f"skip (robots.txt): {url}", file=sys.stderr)
        return None
    throttle.wait(url)
    try:
        return http_get(url, timeout=timeout)
    except RuntimeError as e:
        print(f"skip {url}: {e}", file=sys.stderr)
        return None


def find_documents(iso3: str, robots, throttle: Throttle, since: str | None, until: str | None,
                   skip: set[str]) -> list[dict]:
    """Classified cards of one country inside the date window, newest first (not yet opened)."""
    host, lang = HOSTS[iso3]
    found: dict[str, dict] = {}
    for term in TERMS[lang]:
        for page in range(LISTING_PAGES):
            body = _get(listing_url(host, lang, term, page), robots, throttle)
            if body is None:
                break
            cards = parse_listing(body.decode("utf-8", "replace"), host)
            for c in cards:
                kind = classify_title(c["title"])
                if kind and c["nid"] not in found:
                    found[c["nid"]] = {**c, "docty": kind}
            if len(cards) < PAGE_SIZE:
                break
    out = []
    for c in found.values():
        if f"{host}:{c['nid']}" in skip:
            continue
        if not c["date"]:
            print(f"skip (no readable date): {c['url']}", file=sys.stderr)
            continue
        if (since and c["date"] < since) or (until and c["date"] > until):
            continue
        out.append(c)
    return sorted(out, key=lambda c: c["date"], reverse=True)


def cmd_fetch(args: argparse.Namespace) -> int:
    wanted = [c.strip().upper() for c in (args.countries or "").split(",") if c.strip()]
    for c in wanted:
        if c not in HOSTS:
            print(f"no host known for {c} (known: {', '.join(sorted(HOSTS))})", file=sys.stderr)
    targets = [c for c in wanted if c in HOSTS] if wanted else sorted(HOSTS)
    out = Path(args.out)
    (out / "files").mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    have = {str(r["id"]): r for r in read_meta(meta_path) if (out / r["path"]).exists()}

    robots, throttle = Robots(), Throttle(args.delay)
    added = 0
    with meta_path.open("a") as meta_out:
        for iso3 in targets:
            host, lang = HOSTS[iso3]
            print(f"== {iso3} ({host}) ==")
            docs = find_documents(iso3, robots, throttle, args.since, args.until, set(have))
            n = 0
            for d in docs:
                if n >= args.limit:
                    break
                body = _get(d["url"], robots, throttle)
                if body is None:
                    continue
                link = pick_download(parse_detail(body.decode("utf-8", "replace"), host)["downloads"], lang)
                if not link:
                    print(f"skip (no download link on the detail page): {d['url']}", file=sys.stderr)
                    continue
                data = _get(link, robots, throttle, timeout=120)
                if data is None:
                    continue
                if not data.startswith(b"%PDF"):
                    print(f"skip {d['url']}: not a PDF ({len(data)} bytes)", file=sys.stderr)
                    continue
                rel = f"files/{iso3}-{d['nid']}-{slug(d['title'])}.pdf"
                (out / rel).write_bytes(data)
                rec = {
                    "id": f"{host}:{d['nid']}",
                    "path": rel,
                    "title": d["title"],
                    "docty": d["docty"],
                    "country": iso3,
                    "date": d["date"],
                    "url": d["url"],
                    "source_url": link,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                meta_out.write(json.dumps(rec) + "\n")
                meta_out.flush()
                have[rec["id"]] = rec
                n += 1
                added += 1
                print(f"[{iso3} {n}/{args.limit}] {rec['date']} | {d['docty']} | {d['title'][:80]}")
            if n == 0:
                print(f"{iso3}: no document downloaded ({len(docs)} candidate(s) in the date window)")
    print(f"done: {added} new documents, {len(have)} total in {meta_path}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    from concurrent.futures import ThreadPoolExecutor

    wanted = [c.strip().upper() for c in (args.countries or "").split(",") if c.strip()]
    for c in wanted:
        if c not in HOSTS:
            print(f"no host known for {c} (known: {', '.join(sorted(HOSTS))})", file=sys.stderr)
    targets = [c for c in wanted if c in HOSTS] if wanted else sorted(HOSTS)
    robots, throttle = Robots(), Throttle(args.delay)

    def one(iso3: str) -> tuple[str, list[dict]]:
        return iso3, find_documents(iso3, robots, throttle, args.since, args.until, set())

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(one, targets))
    with_docs = 0
    for iso3, docs in results:
        n_fw = sum(d["docty"] == FRAMEWORK for d in docs)
        n_cca = sum(d["docty"] == CCA for d in docs)
        with_docs += bool(docs)
        print(f"{iso3}\t{HOSTS[iso3][0]}\tframeworks={n_fw}\tanalyses={n_cca}")
    print(f"scanned {len(results)} countries: {with_docs} with at least one framework or analysis"
          f" (since={args.since or '-'}, until={args.until or '-'})")
    return 0


def manifest_entry(rec: dict, zip_path: str) -> dict:
    docty = rec.get("docty") or ""
    tags = ["source:un_country_teams", f"id:un_country_teams:{rec['id']}", family_tag("un_country_teams", docty)]
    tags += harvester_type_tags(docty, TYPE_METHOD)  # the sites supply no type field; we classify by title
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
    items, too_big = split_oversized(load_items(out, "un_country_teams"), args.max_entry_mb * mb)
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
    f.add_argument("--countries", help="comma-separated ISO3 codes, e.g. KEN,GTM,SEN (default: every country in HOSTS)")
    f.add_argument("--since", help="earliest document date, YYYY-MM-DD")
    f.add_argument("--until", help="latest document date, YYYY-MM-DD")
    f.add_argument("--limit", type=int, default=5, help="new documents per country (newest first)")
    f.add_argument("--delay", type=float, default=MIN_DELAY, help=f"seconds between requests to a host (minimum {MIN_DELAY:g})")
    sc = sub.add_parser("scan", help="listing-only coverage check (no detail pages, no downloads)")
    sc.add_argument("--countries", help="comma-separated ISO3 codes (default: every country in HOSTS)")
    sc.add_argument("--since", help="earliest document date, YYYY-MM-DD")
    sc.add_argument("--until", help="latest document date, YYYY-MM-DD")
    sc.add_argument("--workers", type=int, default=4,
                    help="hosts scanned in parallel (the UN sites share a firewall that bans an IP by total rate; keep this low)")
    sc.add_argument("--delay", type=float, default=MIN_DELAY, help=f"seconds between requests to a host (minimum {MIN_DELAY:g})")
    b = sub.add_parser("bundle")
    b.add_argument("--out", required=True)
    b.add_argument("--max-mb", type=int, default=90, help="per-zip cap (server per-file upload cap is 100MB)")
    b.add_argument("--max-entry-mb", type=int, default=48, help="skip single files above this (server entry cap is 50MB)")
    return p


# How `publicdocs-load` runs this source (see worldbank.LOAD).
LOAD = {"args": ["countries", "since", "until", "limit", "delay"]}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return {"fetch": cmd_fetch, "scan": cmd_scan, "bundle": cmd_bundle}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
