from pathlib import Path

from publicdocs_harvest.sources import adb as a
from publicdocs_harvest.sources import get_source

FIX = Path(__file__).parent / "fixtures"
LISTING = (FIX / "adb_listing.html").read_text()
IDN = (FIX / "adb_document_idn.html").read_text()
PACIFIC = (FIX / "adb_document_pacific.html").read_text()


def test_listing_parse_keeps_english_only_and_dates():
    items = a.parse_listing(LISTING)
    assert [i["slug"] for i in items] == [
        "pacific-approach-2026-2030", "papua-new-guinea-country-partnership-strategy-2026-2030",
        "indonesia-country-partnership-strategy-2025-2029",
        "turkiye-interim-country-partnership-strategy-2025-2027", "armenia-country-partnership-strategy-2026-2030"]  # the /tg/ and /ru/ copies are dropped
    assert items[0]["url"] == "https://www.adb.org/documents/pacific-approach-2026-2030"
    assert items[2]["title"] == "Indonesia: Country Partnership Strategy (2025-2029)"
    assert items[2]["date"] == "2025-09-30"


def test_document_page_main_pdf_only_and_metadata():
    page = a.parse_document_page(IDN)
    assert page["pdf"] == "https://www.adb.org/sites/default/files/institutional-document/1087341/cps-ino-2025-2029.pdf"
    assert page["date"] == "2025-09-30"
    assert page["title"] == "Indonesia: Country Partnership Strategy (2025-2029)"
    assert page["series"] == "Country Partnership Strategies"
    assert page["countries"] == ["Indonesia"]
    assert page["licence"] == ""  # the page states none: nothing is recorded


def test_licence_read_when_the_page_states_it():
    page = a.parse_document_page(IDN.replace("</body>", "<p>Licensed under CC BY 3.0 IGO.</p></body>"))
    assert page["licence"] == "CC-BY 3.0 IGO"
    row = '<tr><td><span class="h6">License</span></td><td>CC BY-NC-ND 3.0 IGO</td></tr>'
    assert a.parse_document_page(IDN.replace("</table>", row + "</table>"))["licence"] == "CC BY-NC-ND 3.0 IGO"


def test_country_mapping_single_and_regional():
    codes, unmapped = a.map_countries(a.parse_document_page(IDN))
    assert (codes, unmapped) == (["IDN"], [])
    codes, unmapped = a.map_countries(a.parse_document_page(PACIFIC))
    assert set(codes) == {"KIR", "MHL", "FSM", "NRU", "PLW", "WSM", "SLB", "TON", "TUV", "VUT"}  # Naoero = Nauru
    assert unmapped == ["Cook Islands", "Niue"]  # not in the country table: recorded, never guessed


def test_title_countries_and_no_country_regional():
    assert a.title_countries("Papua New Guinea: Country Partnership Strategy (2026-2030)") == ["PNG"]
    assert a.title_countries("Pacific Approach, 2026-2030") == []
    assert a.title_countries("Türkiye: Interim Country Partnership Strategy (2025-2027)") == ["TUR"]


def test_since_until_window_on_listing(monkeypatch):
    pages = {0: LISTING.encode(), 1: b"<html></html>"}
    monkeypatch.setattr(a, "_get", lambda url, robots, throttle, timeout=60: pages[int(url.split("page=")[1]) if "page=" in url else 0])
    got = a.crawl_listing(None, None, "2025-09-20", "2026-09-27")
    assert [i["slug"] for i in got] == ["papua-new-guinea-country-partnership-strategy-2026-2030",
                                         "indonesia-country-partnership-strategy-2025-2029"]
    assert len(a.crawl_listing(None, None, None, None)) == 5
    assert a.crawl_listing(None, None, "2027-01-01", None) == []


def test_fetch_end_to_end_with_regional_and_limit(monkeypatch, tmp_path):
    docs = {"https://www.adb.org/documents/indonesia-country-partnership-strategy-2025-2029": IDN,
            "https://www.adb.org/documents/pacific-approach-2026-2030": PACIFIC}
    opened = []

    class R:
        def allowed(self, url):
            return True

    def fake_get(url, robots, throttle, timeout=60):
        if "/series/" in url:
            return LISTING.encode() if "page=" not in url else b""
        opened.append(url)
        return docs[url].encode()

    monkeypatch.setattr(a, "_get", fake_get)
    monkeypatch.setattr(a, "Robots", R)
    monkeypatch.setattr(a, "Throttle", lambda d: type("T", (), {"wait": lambda self: None})())
    monkeypatch.setattr(a, "http_get", lambda url, **k: b"%PDF-1.7 test")
    assert a.main(["fetch", "--out", str(tmp_path), "--countries", "IDN,WSM", "--since", "2021-01-01", "--limit", "1"]) == 0
    # only Indonesia (named) and the Pacific strategy (names none) are opened; PNG/Tajikistan/Turkiye are not
    assert sorted(opened) == sorted(docs)
    import json
    recs = [json.loads(line) for line in (tmp_path / "meta.jsonl").read_text().splitlines()]
    by = {r["id"]: r for r in recs}
    assert by["indonesia-country-partnership-strategy-2025-2029"]["country"] == "IDN"
    pac = by["pacific-approach-2026-2030"]
    assert pac["country"] == "" and "WSM" in pac["countries"] and pac["countries_unmapped"] == ["Cook Islands", "Niue"]
    assert (tmp_path / pac["path"]).read_bytes().startswith(b"%PDF")
    # resumable: a second run adds nothing and opens no document page
    opened.clear()
    assert a.main(["fetch", "--out", str(tmp_path), "--countries", "IDN,WSM", "--limit", "1"]) == 0
    assert opened == []
    assert len((tmp_path / "meta.jsonl").read_text().splitlines()) == 2


def test_blocked_stops_the_run(monkeypatch, tmp_path):
    from publicdocs_harvest.http import HttpError

    class R:
        def allowed(self, url):
            return True

    def boom(url, timeout=60):
        raise HttpError(403, "Forbidden", url)

    monkeypatch.setattr(a, "Robots", R)
    monkeypatch.setattr(a, "Throttle", lambda d: type("T", (), {"wait": lambda self: None})())
    monkeypatch.setattr(a, "http_get", boom)
    assert a.main(["fetch", "--out", str(tmp_path)]) == 1


def test_manifest_entry_regional_tags():
    rec = {"id": "pacific-approach-2026-2030", "country": "", "countries": ["WSM", "TON"], "date": "2026-09-30",
           "docty": a.DEFAULT_DOCTY, "url": "https://www.adb.org/documents/pacific-approach-2026-2030",
           "title": "Pacific Approach, 2026-2030", "sha256": "ab" * 32}
    e = a.manifest_entry(rec, "x.pdf")
    for tag in ("source:adb", "id:adb:pacific-approach-2026-2030", "iso3:WSM", "iso3:TON", "year:2026",
                "publisher-type:Country Partnership Strategies", "family:country-strategy"):
        assert tag in e["tags"], tag
    assert get_source("adb") is a
