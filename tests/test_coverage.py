import csv
import json
from pathlib import Path

from publicdocs_harvest import coverage, families

CW = families.parse("source,publisher_doc_type,family,notes\n"
                    "worldbank,Poverty Assessment,poverty-social,\n"
                    "undp_nhdr,National Human Development Report,poverty-social,\n"
                    "imf,Article IV,macro,\n"
                    "worldbank,Country Economic Memorandum,macro,\n")


def make(data: Path, source: str, recs: list[dict]) -> None:
    d = data / source
    (d / "files").mkdir(parents=True)
    lines = []
    for i, r in enumerate(recs):
        rel = f"files/{i}.pdf"
        (d / rel).write_bytes(b"%PDF")
        lines.append(json.dumps({"id": f"{source}{i}", "path": rel, "sha256": "x", **r}))
    (d / "meta.jsonl").write_text("\n".join(lines) + "\n")


def test_cascade_counts_what_each_source_adds():
    universe = {"A", "B", "C", "D", "E"}
    steps, left = coverage.cascade({"x": {"A", "B"}, "y": {"B", "C"}, "z": {"C", "Q"}}, ["x", "y", "z"], universe)
    assert steps == [("x", 2), ("y", 1), ("z", 0)] and left == 2
    assert coverage.cascade_line(steps, left, 5) == (
        "x covers 2 -> missing from x: 3 -> y covers 1 -> z covers 0 -> nothing: 2")


def test_harvested_maps_countries_families_and_dates(tmp_path):
    make(tmp_path, "worldbank", [
        {"docty": "Poverty Assessment", "country": "Kenya", "date": "2023-01-01"},
        {"docty": "Country Economic Memorandum", "country": "Egypt, Arab Republic of", "date": "2022-02-02"},
        {"docty": "Country Economic Memorandum", "country": "Kenya", "date": "2019-01-01"},  # too old
        {"docty": "Mystery", "country": "Kenya", "date": "2023-01-01"},
    ])
    make(tmp_path, "undp_nhdr", [{"docty": "National Human Development Report", "country": "BOL", "date": "2024-01-01"}])
    (tmp_path / "worldbank" / "files" / "1.pdf").unlink()  # meta line without its file does not count
    have, un = coverage.harvested(tmp_path, CW, ["worldbank", "imf", "undp_nhdr"], "2021-01-01")
    assert have["poverty-social"] == {"worldbank": {"KEN"}, "undp_nhdr": {"BOL"}}
    assert "macro" not in have
    assert have[families.UNMAPPED] == {"worldbank": {"KEN"}}
    assert un == {("worldbank", "Mystery"): 1}


def test_available_uses_baseline_counts_and_skips_unchecked():
    base = {"sources": {
        "worldbank": {"status": "checked", "counts": {"KEN": {"Poverty Assessment": 2, "Odd": 1},
                                                      "BOL": {"Poverty Assessment": 0}}},
        "afdb": {"status": "not checked", "note": "n"}}}
    avail, un = coverage.available(base, CW)
    assert avail["poverty-social"] == {"worldbank": {"KEN"}}
    assert un == {("worldbank", "Odd"): 1}


def test_cli_report_and_csv(tmp_path, capsys):
    data = tmp_path / "data"
    make(data, "worldbank", [{"docty": "Poverty Assessment", "country": "Kenya", "date": "2023-01-01"}])
    make(data, "undp_nhdr", [{"docty": "National Human Development Report", "country": "BOL", "date": "2024-01-01"}])
    fam_csv = tmp_path / "fam.csv"
    fam_csv.write_text("source,publisher_doc_type,family,notes\n"
                       "worldbank,Poverty Assessment,poverty-social,\n"
                       "undp_nhdr,National Human Development Report,poverty-social,\n"
                       "imf,Article IV,macro,\n")
    base = {"since": "2021-01-01", "until": "2026-11-30", "countries": ["KEN", "BOL", "PER", "TZA"], "sources": {
        "worldbank": {"status": "checked", "counts": {"KEN": {"Poverty Assessment": 1}, "PER": {"Poverty Assessment": 3}}},
        "imf": {"status": "checked", "counts": {"TZA": {"Article IV": 1}}},
        "undp_nhdr": {"status": "checked", "counts": {"BOL": {"National Human Development Report": 1}}},
        "oecd_surveys": {"status": "not checked", "note": "no query written"},
        "un_country_teams": {"status": "checked", "until": "2026-12-07", "counts": {}},
        "afdb": {"status": "blocked", "note": "Cloudflare 403; no route; see #56"}}}
    bpath = tmp_path / "b.json"
    bpath.write_text(json.dumps(base))
    out_csv = tmp_path / "c.csv"
    rc = coverage.main(["--data", str(data), "--families", str(fam_csv), "--baseline", str(bpath), "--csv", str(out_csv)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "poverty-social\n  harvested: 2 of 4 countries (worldbank 1, imf 0, undp_nhdr 1, oecd_surveys 0, un_country_teams 0)" in out
    assert "available: 3 of 4 countries (worldbank 2, imf 0, undp_nhdr 1, oecd_surveys 0, un_country_teams 0)" in out
    assert "worldbank covers 2 -> missing from worldbank: 2 -> imf covers 0 -> undp_nhdr covers 1 -> oecd_surveys covers 0 -> un_country_teams covers 0 -> nothing: 1" in out
    assert "macro\n  harvested: 0 of 4" in out
    assert "worldbank: counted 2021-01-01 to 2026-11-30" in out  # falls back to the top-level window
    assert "un_country_teams: counted 2021-01-01 to 2026-12-07" in out  # its own end date wins
    assert "oecd_surveys: not checked (no query written)" in out
    assert "afdb: blocked (Cloudflare 403; no route; see #56)" in out
    rows = list(csv.DictReader(out_csv.open()))
    by = {r["iso3"]: r for r in rows}
    assert [r["iso3"] for r in rows] == ["BOL", "KEN", "PER", "TZA"]
    assert by["KEN"]["poverty-social"] == "worldbank" and by["KEN"]["poverty-social:available"] == "worldbank"
    assert by["BOL"]["poverty-social"] == "undp_nhdr"
    assert by["PER"]["poverty-social"] == "" and by["PER"]["poverty-social:available"] == "worldbank"
    assert by["TZA"]["macro:available"] == "imf"


def test_cli_without_baseline_and_missing_folder(tmp_path, capsys):
    assert coverage.main(["--data", str(tmp_path / "nope")]) == 2
    make(tmp_path, "worldbank", [{"docty": "Poverty Assessment", "country": "Kenya", "date": "2023-01-01"}])
    assert coverage.main(["--data", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "harvested: 1 of 217 countries" in out and "available" not in out
