"""Availability baseline: how many documents each publisher itself lists per country, no downloads.

Counts come from the publishers' own indexes, by publisher document type (the crosswalk in
``docs/doc-families.csv`` turns them into families later, so editing it never needs a re-query):

- World Bank: one WDS query per country (``count_exact``) asking only for the ``docty_exact`` facet.
- IMF: one Crossref scan of all IMF Staff Country Reports (title ``<Country>: ...``), counted by title type.
- OECD Economic Surveys: one Crossref scan via the harvester's own ``discover`` (one survey per DOI).
- UNDP NHDR: the hdr.undp.org national-reports listing (HTML), reusing the harvester's own parser.

The answers are cached in a JSON file (``docs/baseline.json``) so coverage runs and tests stay offline.
This is the only code here that makes live calls beyond the harvesters themselves. Resumable: countries
already in ``--out`` are skipped.

  uv run publicdocs-baseline --out docs/baseline.json --since 2021-01-01
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
from datetime import date
from pathlib import Path

from .countries import ISO3_TO_NAME, iso3_codes
from .http import get as http_get
from .robots import Robots
from .sources import imf, oecd_surveys, undp_nhdr, worldbank

# Candidate sources with no counts: (status, note). "not built" = a route exists but no module yet;
# "blocked" = no reachable route. Coverage prints "<source>: <status> (<note>)" for each.
CANDIDATES = {
    "afdb": ("blocked", (
        "every AfDB host answers 403 with a Cloudflare challenge from the sandbox and the host; "
        "no route; see #56")),
    "adb": ("not built", (
        "route found (Country Partnership Strategy series on adb.org, robots-allowed, direct PDFs); "
        "about 27-39 of 217 countries; no module built yet (operator decision pending), see #55")),
    "idb": ("blocked", (
        "iadb.org and publications.iadb.org answer 403 (Cloudflare) from the sandbox and the host; "
        "only Crossref/OpenAlex metadata, about 20 countries, PDFs unreachable; no module; see #57")),
}


def wb_doc_type_counts(country: str, since: str, until: str, lang: str | None) -> dict[str, int]:
    """Document counts by WDS ``docty`` for one country, from the facet alone (``rows=0``)."""
    params = {"format": "json", "rows": "0", "fct": "docty_exact", "count_exact": country,
              "strdate": since, "enddate": until}
    if lang:
        params["lang_exact"] = lang
    page = json.loads(http_get(worldbank.API + "?" + urllib.parse.urlencode(params), timeout=60))
    facet = (page.get("documents", {}).get("facets") or {}).get("docty_exact") or {}
    out: dict[str, int] = {}
    for v in facet.values():
        name = " ".join(str(v.get("name") or "").split())
        out[name] = out.get(name, 0) + int(v["count"])
    return out


_IMF_FORMAL = ("the federal democratic republic of ", "democratic republic of ", "islamic republic of ",
               "federated states of ", "people's republic of ", "arab republic of ", "republic of the ",
               "republic of ", "kingdom of the ", "kingdom of ", "principality of ", "union of the ", "union of ",
               "the ")
_IMF_ALIASES = {"lao people's democratic republic": "LAO", "democratic republic of timor-leste": "TLS",
                "democratic republic of são tomé and príncipe": "STP", "democratic republic of são tomé": "STP",
                "republic of kosovo": "XKX", "republic of korea": "KOR"}


def imf_title_country(title: str) -> str | None:
    """ISO3 of the country an IMF staff report title is about (``<Country>: ...``), or None.

    The IMF writes formal names ("Republic of Kazakhstan", "The Gambia", "Kingdom of the Netherlands-Aruba",
    curly apostrophes), so after the plain table lookup the formal prefixes are stripped. Regions and unions
    ("Euro Area", "West African Economic and Monetary Union") and non-English titles give None: those reports
    are not counted for any country.
    """
    name = " ".join(title.split(":", 1)[0].replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-").split())
    low = name.casefold()
    for known in (name, _IMF_ALIASES.get(low, "")):
        if known and len(codes := iso3_codes(known)) == 1:
            return codes[0]
    if low in _IMF_ALIASES:
        return _IMF_ALIASES[low]
    if low.startswith("kingdom of the netherlands-"):  # the part after the dash is the territory
        return imf_title_country(name.split("-", 1)[1]) if "sint maarten" not in low else None
    if low.startswith("people's republic of china-"):
        return "HKG" if "hong kong" in low else "MAC" if "macao" in low or "macau" in low else None
    rest, again = name, True
    while again:  # "The Union of the Comoros": strip one formal prefix at a time
        again = False
        for prefix in _IMF_FORMAL:
            if rest.casefold().startswith(prefix):
                rest, again = rest[len(prefix):], True
                if len(codes := iso3_codes(rest)) == 1:
                    return codes[0]
                break
    return None


def imf_page(since: str, until: str, cursor: str, rows: int = 1000) -> dict:
    flt = f"prefix:{imf.PREFIX},container-title:{imf.SERIES},from-pub-date:{since},until-pub-date:{until}"
    params = {"filter": flt, "rows": str(rows), "select": "DOI,title,subtitle", "cursor": cursor}
    return json.loads(http_get(imf.API + "?" + urllib.parse.urlencode(params), timeout=90))


def imf_counts(since: str, until: str, page=None, delay: float = 1.0) -> dict[str, dict[str, int]]:
    """ISO3 -> {IMF title type: reports}, from one cursor scan of every IMF Staff Country Report in Crossref.

    A single scan (a few thousand titles) is complete, unlike fuzzy per-country queries. Titles that are not a
    country (regions, unions) or not in English are not counted for any country.
    """
    page = page or imf_page
    seen: set[str] = set()
    out: dict[str, dict[str, int]] = {}
    cursor = "*"
    while True:
        msg = page(since, until, cursor)["message"]
        items = msg.get("items") or []
        if not items:
            break
        for it in items:
            title = imf.full_title(it)
            doi = it.get("DOI")
            iso3 = imf_title_country(title) if doi and doi not in seen else None
            if doi:
                seen.add(doi)
            if iso3:
                kind = imf.doc_type(title)
                out.setdefault(iso3, {})[kind] = out.get(iso3, {}).get(kind, 0) + 1
        cursor = msg["next-cursor"]
        time.sleep(delay)
    return dict(sorted(out.items()))


def oecd_counts(since: str, until: str, page=None, delay: float = 1.0) -> dict[str, dict[str, int]]:
    """ISO3 -> {"Economic Survey": surveys}, from one Crossref scan with the harvester's own ``discover``."""
    surveys = oecd_surveys.discover(since, until, page=page or oecd_surveys.crossref_page, delay=delay)
    out: dict[str, dict[str, int]] = {}
    for s in surveys:
        kinds = out.setdefault(s["country"], {})
        kinds[oecd_surveys.DOCTY] = kinds.get(oecd_surveys.DOCTY, 0) + 1
    return dict(sorted(out.items()))


def nhdr_step(state: dict, since: str, robots, throttle, deadline: float, save, max_pages: int = 20) -> bool:
    """Advance the NHDR count by whole units (the untagged-listing walk, then one country at a time).

    ``state`` is persisted through ``save()`` after each unit, so an interrupted or time-boxed run resumes.
    Returns True when every country is done. ``state["reports"]`` is ISO3 -> {report slug: date}.
    """
    reports: dict[str, dict[str, str]] = state.setdefault("reports", {})
    if "facets" not in state:
        body = undp_nhdr._get(undp_nhdr.listing_url(None), robots, throttle)
        if body is None:
            raise RuntimeError("cannot read the NHDR national reports listing")
        state["facets"] = undp_nhdr.parse_country_facets(body.decode("utf-8", "replace"))
        save()
    if not state.get("untagged_done"):
        if time.monotonic() > deadline:
            return False
        for iso3, reps in undp_nhdr.recent_untagged(robots, throttle, since, max_pages).items():
            reports.setdefault(iso3, {}).update({r["slug"]: r["date"] for r in reps})
        state["untagged_done"] = True
        save()
    done = set(state.setdefault("done", []))
    for iso3, facet in sorted(state["facets"].items()):
        if iso3 in done:
            continue
        if time.monotonic() > deadline:
            return False
        reps = undp_nhdr.country_reports(facet, [], robots, throttle, since, None, set())
        if reps:
            reports.setdefault(iso3, {}).update({r["slug"]: r["date"] for r in reps})
        state["done"].append(iso3)
        save()
    return True


def nhdr_counts(state: dict) -> dict[str, dict[str, int]]:
    """ISO3 -> {NHDR type: report count} from a finished ``nhdr_step`` state."""
    return {iso3: {undp_nhdr.DOCTY: len(r)} for iso3, r in sorted(state.get("reports", {}).items()) if r}


def _load(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def _save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", required=True, help="baseline JSON to write (existing countries are kept and skipped)")
    p.add_argument("--since", default="2021-01-01")
    p.add_argument("--until", default=None, help="default: today")
    p.add_argument("--lang", default="English", help='World Bank document language ("any" = all; the harvester default is English)')
    p.add_argument("--sources", default="worldbank,imf,oecd_surveys,undp_nhdr")
    p.add_argument("--max-seconds", type=float, default=480, help="time box for the UNDP step (resumable; rerun to continue)")
    p.add_argument("--delay", type=float, default=1.0, help="seconds between API requests")
    args = p.parse_args()
    until = args.until or date.today().isoformat()
    lang = None if args.lang.lower() == "any" else args.lang
    wanted = {s.strip() for s in args.sources.split(",")}
    out = Path(args.out)
    data = _load(out)
    data.update({"version": 1, "since": args.since, "until": until, "lang": args.lang,
                 "generated": date.today().isoformat(), "countries": sorted(ISO3_TO_NAME)})
    srcs = data.setdefault("sources", {})

    if "worldbank" in wanted:
        s = srcs.setdefault("worldbank", {"status": "checked", "counts": {},
                            "method": "WDS docty_exact facet per count_exact country (rows=0, no downloads)"})
        for i, (iso3, name) in enumerate(sorted(ISO3_TO_NAME.items()), 1):
            if iso3 in s["counts"]:
                continue
            s["counts"][iso3] = wb_doc_type_counts(name, args.since, until, lang)
            print(f"worldbank [{i}/{len(ISO3_TO_NAME)}] {iso3}: {sum(s['counts'][iso3].values())}", file=sys.stderr)
            _save(out, data)
            time.sleep(args.delay)
    if "imf" in wanted:
        counts = imf_counts(args.since, until, delay=args.delay)
        srcs["imf"] = {"status": "checked", "counts": counts,
                       "method": "Crossref cursor scan of IMF Staff Country Reports (prefix 10.5089), titles '<Country>: ...'"}
        print(f"imf: {len(counts)} countries, {sum(sum(v.values()) for v in counts.values())} reports", file=sys.stderr)
    if "oecd_surveys" in wanted:
        counts = oecd_counts(args.since, until, delay=args.delay)
        srcs["oecd_surveys"] = {"status": "checked", "counts": counts,
                                "method": "Crossref cursor scan of OECD Economic Surveys (prefix 10.1787), titles 'OECD Economic Surveys: <Country> <Year>'"}
        print(f"oecd_surveys: {len(counts)} countries, {sum(sum(v.values()) for v in counts.values())} surveys", file=sys.stderr)
    if "undp_nhdr" in wanted:
        st = srcs.setdefault("undp_nhdr", {"status": "partial", "counts": {},
                             "method": "hdr.undp.org national reports listing; one report page read per report for its date"})
        if st["status"] == "checked":
            print("undp_nhdr: already checked (delete the entry to redo it)", file=sys.stderr)
            wanted.discard("undp_nhdr")
    if "undp_nhdr" in wanted:
        throttle = undp_nhdr.Throttle(max(args.delay, undp_nhdr.MIN_DELAY))
        deadline = time.monotonic() + args.max_seconds
        finished = nhdr_step(st, args.since, Robots(), throttle, deadline, lambda: _save(out, data))
        st["counts"] = nhdr_counts(st)
        if finished:
            st["status"] = "checked"
            for k in ("facets", "done", "untagged_done", "reports"):  # keep the file to the answers
                st.pop(k, None)
        print(f"undp_nhdr: {'finished' if finished else 'PARTIAL, rerun to continue'}; "
              f"{len(st['counts'])} countries with a report since {args.since}", file=sys.stderr)
    for name, (status, why) in CANDIDATES.items():
        srcs.setdefault(name, {"status": status, "note": why})
    _save(out, data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
