import json
from pathlib import Path

import pytest

from publicdocs_harvest import http
from publicdocs_harvest.sources import get_source
from publicdocs_harvest.sources import oecd_surveys as o

FIX = Path(__file__).parent / "fixtures"
CROSSREF = json.loads((FIX / "oecd_crossref_page.json").read_text())
ALEX = json.loads((FIX / "oecd_openalex_work.json").read_text())
LANDING = (FIX / "oecd_landing.html").read_text()
PDF = b"%PDF-1.4 fake"


def test_survey_country_maps_names_and_the_korea_alias():
    assert o.survey_country("OECD Economic Surveys: Bulgaria 2026") == ("BGR", "2026")
    assert o.survey_country("OECD Economic Surveys: Czech Republic 2023") == ("CZE", "2023")
    assert o.survey_country("OECD Economic Surveys: Korea 2024") == ("KOR", "2024")
    assert o.survey_country("OECD Economic Surveys: European Union and Euro Area 2023") == (None, "2023")
    assert o.survey_country("Estudios Económicos de la OCDE: Perú 2025") == (None, None)
    assert o.survey_country("OECD Economic Outlook, Volume 2024") == (None, None)


def test_parse_surveys_keeps_english_country_titles_under_the_oecd_prefix():
    got = o.parse_surveys(CROSSREF["message"]["items"])
    assert [(s["doi"], s["country"], s["date"]) for s in got] == [
        ("10.1787/08af497f-en", "BGR", "2026-02-10"),
        ("10.1787/5ca812a4-en", "BGR", "2023-03-01"),
        ("10.1787/aaaa0001-en", "KOR", "2024-12"),
    ]
    assert got[0]["url"].endswith("bulgaria-2026_08af497f-en.html")


def test_discover_follows_the_cursor_until_an_empty_page():
    calls = []

    def page(since, until, cursor):
        calls.append((since, until, cursor))
        return CROSSREF if cursor == "*" else {"message": {"items": [], "next-cursor": "x"}}

    got = o.discover("2021-01-01", None, page=page, delay=0)
    assert len(got) == 3
    assert [c[2] for c in calls] == ["*", "AoJ-fixture"]
    assert calls[0][:2] == ("2021-01-01", None)


def test_landing_pdfs_meta_tag_first_resolved_deduplicated_http_only():
    base = "https://www.oecd.org/en/publications/oecd-economic-surveys-bulgaria-2023_5ca812a4-en.html"
    assert o.landing_pdfs(LANDING, base) == [
        "https://www.oecd.org/en/publications/reports/bulgaria-2023.pdf",
        "https://www.oecd.org/content/dam/oecd/en/publications/reports/bulgaria-2023-overview.PDF?download=1",
    ]
    assert o.landing_pdfs("<html>Just a moment...</html>", base) == []


def test_openalex_pdf_urls_best_location_first_and_no_javascript_urls():
    assert o.openalex_pdf(ALEX) == [
        "https://www.oecd.org/content/dam/oecd/en/publications/reports/2026/02/oecd-economic-surveys-bulgaria-2026_4dccf790/08af497f-en.pdf"]
    assert o.openalex_pdf({"best_oa_location": None, "locations": []}) == []


def test_host_throttle_has_a_two_second_floor_per_host(monkeypatch):
    assert o.HostThrottle(0.1).delay == 2.0 and o.HostThrottle(5).delay == 5
    slept = []
    monkeypatch.setattr(o.time, "sleep", slept.append)
    t = o.HostThrottle(2)
    t.wait("https://www.oecd.org/a")
    t.wait("https://api.example.org/b")  # another host: no wait
    assert slept == []
    t.wait("https://www.oecd.org/c")
    assert len(slept) == 1 and 0 < slept[0] <= 2


def test_manifest_entry_tags():
    rec = {"id": "10.1787/08af497f-en", "country": "BGR", "date": "2026-02-10", "docty": o.DOCTY, "title": "  OECD  Economic Surveys: Bulgaria 2026 ",
           "url": "https://www.oecd.org/en/publications/x.html", "sha256": "ab" * 32}
    e = o.manifest_entry(rec, "oecd.pdf")
    assert e["title"] == "OECD Economic Surveys: Bulgaria 2026"
    for tag in ("source:oecd_surveys", "id:oecd_surveys:10.1787/08af497f-en", "doi:10.1787/08af497f-en", "country:BGR",
                "iso3:BGR", "year:2026", "url:https://www.oecd.org/en/publications/x.html",
                "harvester-type:Economic Survey", "type-method:oecd-surveys-fixed-v1", "family:macro-economic-assessment"):
        assert tag in e["tags"]
    assert not [t for t in e["tags"] if t.startswith(("docty:", "publisher-type:"))]
    assert get_source("oecd_surveys") is o


class Robots:
    """Allows everything except paths under /content/dam/oecd/, as the real robots.txt does."""

    def allowed(self, url):
        return "/content/dam/oecd/" not in url


@pytest.fixture
def offline(monkeypatch):
    """Serve fixtures for Crossref, OpenAlex and oecd.org; record every URL asked. ``world`` tunes the answers."""
    asked: list[str] = []
    world = {"alex": ALEX, "landing": LANDING, "landing_status": 200, "pdf": PDF}

    def fake_get(url, timeout=120, **kw):
        asked.append(url)
        if url.startswith(o.CROSSREF):
            return json.dumps(CROSSREF if "cursor=%2A" in url else {"message": {"items": []}}).encode()
        if url.startswith(o.OPENALEX):
            return json.dumps(world["alex"]).encode()
        if url.endswith(".html"):
            if world["landing_status"] != 200:
                raise http.HttpError(world["landing_status"], "<html>Just a moment...</html>", url)
            return world["landing"].encode()
        return world["pdf"]

    monkeypatch.setattr(o, "http_get", fake_get)
    monkeypatch.setattr(o, "Robots", Robots)
    monkeypatch.setattr(o.HostThrottle, "wait", lambda self, url: None)
    monkeypatch.setattr(o.time, "sleep", lambda s: None)
    return asked, world


def run_fetch(tmp_path, *extra):
    ns = o.build_parser().parse_args(["fetch", "--out", str(tmp_path), *extra])
    return o.cmd_fetch(ns)


def test_fetch_takes_landing_page_pdf_when_openalex_url_is_robots_disallowed_then_resumes(offline, tmp_path):
    asked, _world = offline
    assert run_fetch(tmp_path, "--countries", "BGR,KOR", "--since", "2021-01-01", "--limit", "1") == 0
    recs = [json.loads(line) for line in (tmp_path / "meta.jsonl").read_text().splitlines()]
    # newest Bulgaria survey: OpenAlex PDF is under /content/dam/oecd/ (disallowed) and its landing page is
    # served by the fixture, whose first PDF is allowed; Korea has the same fixture pages
    assert [r["id"] for r in recs] == ["10.1787/08af497f-en", "10.1787/aaaa0001-en"]
    r = recs[0]
    assert r["country"] == "BGR" and r["date"] == "2026-02-10" and r["docty"] == "Economic Survey"
    assert r["source_url"] == "https://www.oecd.org/en/publications/reports/bulgaria-2023.pdf"
    assert r["url"].endswith("bulgaria-2026_08af497f-en.html")
    assert (tmp_path / r["path"]).read_bytes() == PDF
    assert not any("/content/dam/oecd/" in u for u in asked)  # what robots.txt forbids is never requested
    # second run: --limit counts NEW documents, so Bulgaria moves on to its older survey and Korea is done
    assert run_fetch(tmp_path, "--countries", "BGR,KOR", "--since", "2021-01-01", "--limit", "1") == 0
    ids = [json.loads(line)["id"] for line in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert ids == ["10.1787/08af497f-en", "10.1787/aaaa0001-en", "10.1787/5ca812a4-en"]  # no duplicates


def test_fetch_records_nothing_when_robots_and_the_bot_wall_block_every_route(offline, tmp_path, capsys):
    asked, world = offline
    world["landing_status"] = 403
    assert run_fetch(tmp_path, "--countries", "BGR", "--limit", "5") == 0
    assert (tmp_path / "meta.jsonl").read_text() == ""
    err = capsys.readouterr().err
    assert "skip (robots.txt) 10.1787/08af497f-en pdf: https://www.oecd.org/content/dam/oecd/" in err
    assert "HTTP 403 from https://www.oecd.org/en/publications/oecd-economic-surveys-bulgaria-2026_08af497f-en.html" in err
    assert "Just a moment" not in err  # the challenge page body is not echoed
    landing = [u for u in asked if u.endswith(".html")]
    assert len(landing) == o.MAX_MISSES  # older editions are left alone after two misses


def test_fetch_skips_a_body_that_is_not_a_pdf(offline, tmp_path, capsys):
    _asked, world = offline
    world["pdf"] = b"<html>sign in</html>"
    assert run_fetch(tmp_path, "--countries", "KOR", "--limit", "1") == 0
    assert (tmp_path / "meta.jsonl").read_text() == ""
    assert "not a PDF" in capsys.readouterr().err


def test_fetch_rejects_unknown_country_code_and_reports_countries_without_a_survey(offline, tmp_path, capsys):
    assert run_fetch(tmp_path, "--countries", "XXX") == 2
    assert run_fetch(tmp_path, "--countries", "FRA") == 0
    assert "no Economic Survey listed for FRA" in capsys.readouterr().err


def test_bundle_writes_a_zip_with_the_manifest(offline, tmp_path):
    assert run_fetch(tmp_path, "--countries", "KOR", "--limit", "1") == 0
    ns = o.build_parser().parse_args(["bundle", "--out", str(tmp_path)])
    assert o.cmd_bundle(ns) == 0
    import zipfile
    with zipfile.ZipFile(tmp_path / "bundles" / "part-001.zip") as z:
        names = z.namelist()
        manifest = [json.loads(line) for line in z.read("manifest.jsonl").decode().splitlines()]
    assert "manifest.jsonl" in names and len(names) == 2
    assert manifest[0]["id"] == "oecd_surveys:10.1787/aaaa0001-en"
