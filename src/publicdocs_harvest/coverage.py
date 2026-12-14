"""Coverage by document family: what we harvested, what the publishers say exists, and the gaps.

Reads ``<data>/<source>/meta.jsonl`` for each source (read-only), maps every record's document type to a
family through the crosswalk (``docs/doc-families.csv``), and prints per family how many of the countries in
``countries.py`` are covered, plus a gap cascade (missing from the first source -> covered by the next ->
... -> nothing). With ``--baseline`` (from ``publicdocs-baseline``) the same is shown for what the publishers
list. ``--csv`` writes a country x family matrix for spreadsheets.

  uv run publicdocs-coverage --data /opt/data/fand-pilot --families docs/doc-families.csv \\
      --baseline docs/baseline.json --csv coverage.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

from . import families as fam
from .countries import ISO3_TO_NAME, iso3_codes
from .meta import read_meta

DEFAULT_ORDER = ["worldbank", "imf", "undp_nhdr", "oecd_surveys", "un_country_teams"]

Sets = dict[str, dict[str, set[str]]]  # family -> source -> ISO3 codes


def record_countries(rec: dict) -> list[str]:
    """ISO3 codes of a meta record's country (a WDS/IMF name, or the ISO3 code UNDP stores)."""
    value = (rec.get("country") or "").strip()
    extra = [c for c in rec.get("countries") or [] if c in ISO3_TO_NAME]  # regional documents list every member
    if value.upper() in ISO3_TO_NAME:
        return list(dict.fromkeys([value.upper(), *extra]))
    return list(dict.fromkeys([*iso3_codes(value), *extra]))


def harvested(data: Path, cw: fam.Crosswalk, sources: list[str], since: str | None) -> tuple[Sets, dict]:
    """Countries with a harvested file, by family and source; also {(source, type): files} of unmapped types."""
    out: Sets = defaultdict(lambda: defaultdict(set))
    unmapped: dict[tuple[str, str], int] = defaultdict(int)
    for source in sources:
        folder = data / source
        for rec in read_meta(folder / "meta.jsonl"):
            if not (folder / rec["path"]).exists() or (since and (rec.get("date") or "")[:10] < since):
                continue
            family = cw.family(source, rec.get("docty"))
            if family == fam.UNMAPPED:
                unmapped[(source, rec.get("docty") or "")] += 1
            out[family][source].update(record_countries(rec))
    return out, unmapped


def window(baseline: dict, source: str) -> tuple[str | None, str | None]:
    """(since, until) a baseline source was counted over: its own entry's values, else the file's top-level ones."""
    info = (baseline.get("sources") or {}).get(source) or {}
    return info.get("since") or baseline.get("since"), info.get("until") or baseline.get("until")


def available(baseline: dict, cw: fam.Crosswalk) -> tuple[Sets, dict]:
    """Countries the publishers list at least one document for, by family and source."""
    out: Sets = defaultdict(lambda: defaultdict(set))
    unmapped: dict[tuple[str, str], int] = defaultdict(int)
    for source, info in (baseline.get("sources") or {}).items():
        if info.get("status") == "not checked":
            continue
        for iso3, types in (info.get("counts") or {}).items():
            for doc_type, n in types.items():
                if n <= 0:
                    continue
                family = cw.family(source, doc_type)
                if family == fam.UNMAPPED:
                    unmapped[(source, doc_type)] += n
                out[family][source].add(iso3)
    return out, unmapped


def cascade(by_source: dict[str, set[str]], order: list[str], universe: set[str]) -> tuple[list[tuple[str, int]], int]:
    """([(source, countries it adds among those the earlier sources miss)], countries nobody covers)."""
    missing = set(universe)
    steps = []
    for source in order:
        got = missing & by_source.get(source, set())
        steps.append((source, len(got)))
        missing -= got
    return steps, len(missing)


def cascade_line(steps: list[tuple[str, int]], left: int, universe_size: int) -> str:
    first, n = steps[0]
    parts = [f"{first} covers {n}", f"missing from {first}: {universe_size - n}"]
    parts += [f"{s} covers {k}" for s, k in steps[1:]]
    return " -> ".join(parts + [f"nothing: {left}"])


def union(by_source: dict[str, set[str]]) -> set[str]:
    return set().union(*by_source.values()) if by_source else set()


def per_source(by_source: dict[str, set[str]], order: list[str]) -> str:
    return ", ".join(f"{s} {len(by_source.get(s, ()))}" for s in order)


def report(cw: fam.Crosswalk, have: Sets, avail: Sets | None, order: list[str], universe: set[str]) -> str:
    lines: list[str] = []
    names = list(cw.families) + ([fam.UNMAPPED] if fam.UNMAPPED not in cw.families else [])
    size = len(universe)
    for name in names:
        h = {s: v & universe for s, v in have.get(name, {}).items()}
        a = {s: v & universe for s, v in avail.get(name, {}).items()} if avail is not None else None
        if not h and not a:
            continue
        lines.append(f"{name}")
        lines.append(f"  harvested: {len(union(h))} of {size} countries ({per_source(h, order)})")
        if h:
            lines.append("    gap cascade: " + cascade_line(*cascade(h, order, universe), size))
        if a is not None:
            lines.append(f"  available: {len(union(a))} of {size} countries ({per_source(a, order)})")
            if a:
                lines.append("    gap cascade: " + cascade_line(*cascade(a, order, universe), size))
        lines.append("")
    return "\n".join(lines)


def write_csv(path: Path, cw: fam.Crosswalk, have: Sets, avail: Sets | None, universe: set[str]) -> None:
    names = [n for n in list(cw.families) + [fam.UNMAPPED] if n in have or (avail and n in avail)]
    header = ["iso3", "country"]
    for n in names:
        header += [n] + ([f"{n}:available"] if avail is not None else [])
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for iso3 in sorted(universe):
            row = [iso3, ISO3_TO_NAME.get(iso3, "")]
            for n in names:
                row.append("+".join(s for s, v in have.get(n, {}).items() if iso3 in v))
                if avail is not None:
                    row.append("+".join(s for s, v in avail.get(n, {}).items() if iso3 in v))
            w.writerow(row)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", required=True, help="folder holding one sub-folder per source, each with meta.jsonl")
    p.add_argument("--families", help="crosswalk CSV (default: the packaged docs/doc-families.csv)")
    p.add_argument("--baseline", help="baseline JSON from publicdocs-baseline (adds the publishers' own counts)")
    p.add_argument("--order", default=",".join(DEFAULT_ORDER), help="source order for the gap cascade")
    p.add_argument("--since", help="ignore harvested documents dated before this (default: the baseline's, else none)")
    p.add_argument("--csv", help="write the country x family matrix here")
    args = p.parse_args(argv)

    cw = fam.load(args.families) if args.families else fam.load(fam.default_path())
    order = [s.strip() for s in args.order.split(",") if s.strip()]
    baseline = json.loads(Path(args.baseline).read_text()) if args.baseline else None
    universe = set(baseline["countries"]) if baseline else set(ISO3_TO_NAME)
    since = args.since or (baseline or {}).get("since")
    data = Path(args.data)
    if not data.is_dir():
        print(f"error: {data} is not a folder", file=sys.stderr)
        return 2

    have, un_h = harvested(data, cw, order, since)
    avail, un_a = available(baseline, cw) if baseline else (None, {})
    print(f"Document-family coverage, {len(universe)} countries" + (f", documents since {since}" if since else ""))
    print(f"crosswalk: {len(cw.map)} document types in {len(cw.families)} families (a DRAFT; experts own it)\n")
    print(report(cw, have, avail, order, universe))
    for label, un in (("harvested", un_h), ("available", un_a)):
        for (source, doc_type), n in sorted(un.items()):
            print(f"unmapped {label} type: {source}: {doc_type or '(empty)'} ({n})")
    if baseline:
        for source, info in sorted(baseline.get("sources", {}).items()):
            if info.get("status") == "checked":
                lo, hi = window(baseline, source)
                print(f"{source}: counted {lo or '?'} to {hi or '?'}")
            else:
                print(f"{source}: {info.get('status')}" + (f" ({info['note']})" if info.get("note") else ""))
    if args.csv:
        write_csv(Path(args.csv), cw, have, avail, universe)
        print(f"wrote {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
