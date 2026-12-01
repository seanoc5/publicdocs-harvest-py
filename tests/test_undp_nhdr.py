import json
from pathlib import Path

import pytest

from publicdocs_harvest import countries
from publicdocs_harvest.sources import get_source
from publicdocs_harvest.sources import undp_nhdr as u

FIX = Path(__file__).parent / "fixtures"
LISTING = (FIX / "nhdr_listing.html").read_text()
REPORT = (FIX / "nhdr_report.html").read_text()


def test_country_facets_skip_regions_and_decode_entities():
    assert u.parse_country_facets(LISTING) == {"BEN": "403", "TTO": "583", "BOL": "588"}


def test_listing_items():
    items = u.parse_listing(LISTING)
    assert [i["slug"] for i in items] == ["citizenship-new-social-contract", "bolivia-old-report",
                                          "human-development-report-2025"]
    assert items[0]["tagline"] == "Iraq National Human Development Report 2025"
    assert items[0]["url"] == "https://hdr.undp.org/content/citizenship-new-social-contract"
    assert items[1]["title"] == "Los cambios detrás del cambio"


def test_report_page_date_and_main_pdf():
    page = u.parse_report_page(REPORT)
    assert page["date"] == "2025-12-08"
    assert len(page["pdfs"]) == 5
    assert u.pick_pdf(page["pdfs"]) == (
        "https://hdr.undp.org/system/files/documents/national-report-document/iraqnhdr2025english.pdf")


def test_pick_pdf_never_global_and_falls_back_to_other_language():
    assert u.pick_pdf([("https://hdr.undp.org/system/files/documents/global-report-document/x.pdf", "x")]) is None
    only_spanish = [("https://hdr.undp.org/system/files/documents/bolivia2010.pdf", "Informe")]
    assert u.pick_pdf(only_spanish) == only_spanish[0][0]


def test_countries_in_text_longest_name_wins():
    assert countries.countries_in_text("Iraq National Human Development Report 2025") == ["IRQ"]
    assert countries.countries_in_text("Equatorial Guinea report") == ["GNQ"]
    assert countries.countries_in_text("Nigeria and Niger") == ["NGA", "NER"]
    assert countries.countries_in_text("Global trends") == []


def test_manifest_entry_tags():
    rec = {"id": "slug", "country": "IRQ", "date": "2025-12-08", "docty": u.DOCTY, "url": "https://hdr.undp.org/content/slug",
           "title": "  A  T ", "sha256": "ab" * 32}
    e = u.manifest_entry(rec, "nhdr.pdf")
    assert e["title"] == "A T"
    for tag in ("source:undp_nhdr", "id:undp_nhdr:slug", "iso3:IRQ", "year:2025", "country:IRQ"):
        assert tag in e["tags"]
    # UNDP supplies no type field; the harvester assigns it
    assert "harvester-type:National Human Development Report" in e["tags"] and "type-method:undp-nhdr-fixed-v1" in e["tags"]
    assert not [t for t in e["tags"] if t.startswith(("docty:", "publisher-type:"))]
    assert get_source("undp_nhdr") is u


def test_throttle_enforces_two_seconds_minimum():
    assert u.Throttle(0.1).delay == 2.0
    assert u.Throttle(5).delay == 5


@pytest.fixture
def offline(monkeypatch):
    """Serve the fixtures for hdr.undp.org URLs; record every requested URL."""
    asked = []
    pdf = b"%PDF-1.4 fake"

    def fake_get(url, timeout=120, **kw):
        asked.append(url)
        if url.endswith(".pdf"):
            return b"<html>not a pdf</html>" if "nothing" in url else pdf
        if "/content/citizenship-new-social-contract" in url:
            return REPORT.encode()
        if "/content/" in url:
            return b"<h1>no pdf here</h1>"
        return LISTING.encode()

    monkeypatch.setattr(u, "http_get", fake_get)
    monkeypatch.setattr(u, "_get", lambda url, robots, throttle, timeout=60: fake_get(url))
    monkeypatch.setattr(u.Throttle, "wait", lambda self: None)
    monkeypatch.setattr(u, "Robots", lambda: type("R", (), {"allowed": staticmethod(lambda url: True)})())
    return asked


def test_fetch_downloads_untagged_recent_report_and_resumes(offline, tmp_path):
    args = ["fetch", "--out", str(tmp_path), "--countries", "IRQ,BEN", "--since", "2021-01-01", "--limit", "1"]
    ns = u.build_parser().parse_args(args)
    assert u.cmd_fetch(ns) == 0
    recs = [json.loads(line) for line in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert [r["id"] for r in recs] == ["citizenship-new-social-contract"]
    r = recs[0]
    assert r["country"] == "IRQ" and r["date"] == "2025-12-08"
    assert r["source_url"].endswith("iraqnhdr2025english.pdf")
    assert (tmp_path / r["path"]).read_bytes().startswith(b"%PDF")
    n = len(offline)
    assert u.cmd_fetch(ns) == 0  # second run: already have it, no second download
    assert not any(url.endswith(".pdf") for url in offline[n:])
    assert len((tmp_path / "meta.jsonl").read_text().splitlines()) == 1




def test_untagged_scan_with_country_filter_does_not_stop_early(monkeypatch):
    def page(n):  # three Iraq-free pages, then a page with the Iraq report
        card = ('<li class="view-item"><a href="https://hdr.undp.org/content/{s}"><h3 class="title">{t}</h3>'
                '<div class="tagline"><em>{t}</em></div></a></li>')
        if n == 3:
            return card.format(s="iraq-new", t="Iraq National Human Development Report 2025")
        return card.format(s=f"peru-{n}", t="Peru National Human Development Report 2025")

    def fake_get(url, robots, throttle, timeout=60):
        if "/content/iraq-new" in url:
            return REPORT.encode()
        if "/content/" in url:
            return REPORT.encode()
        n = int(url.split("page=")[1]) if "page=" in url else 0
        return page(n).encode()

    monkeypatch.setattr(u, "_get", fake_get)
    monkeypatch.setattr(u, "PAGE_SIZE", 1)
    found = u.recent_untagged(None, None, "2021-01-01", 10, {"IRQ"})
    assert [r["slug"] for r in found["IRQ"]] == ["iraq-new"]
