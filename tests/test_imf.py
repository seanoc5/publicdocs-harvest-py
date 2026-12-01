import argparse
import json
from pathlib import Path

from publicdocs_harvest.sources import imf

FIX = Path(__file__).parent / "fixtures"
PAGE = "https://www.imf.org/en/publications/cr/issues/2025/06/02/bolivia-2025-article-iv-consultation-press-release-staff-report-and-statement-by-the-567384"


def test_matches_country_fuzzy_results_filtered():
    assert imf.matches_country("Bolivia", "Bolivia")
    assert imf.matches_country("Bolivia: 2021 Article IV Consultation-Press Release", "Bolivia")
    assert not imf.matches_country("Fix vs. Float: Evaluating Bolivia", "Bolivia")
    assert not imf.matches_country("Bolivia and Peru", "Bolivia")


def test_doc_type():
    assert imf.doc_type("Brazil: Selected Issues") == "Selected Issues"
    assert imf.doc_type("India: 2021 Article IV Consultation-Press Release; Staff Report") == "Article IV"
    assert imf.doc_type("Bolivia") == "Country Report"


def test_landing_cid_and_report_number():
    item = {"resource": {"primary": {"URL": "https://elibrary.imf.org/view/journals/002/2025/116/002.2025.issue-116-en.xml?cid=567384-com-dsp-crossref"}}}
    land = imf.landing_url(item)
    assert land.endswith("issue-116-en.xml")
    assert imf.cid(item) == "567384"
    plain = {"resource": {"primary": {"URL": land + "?cid=567384"}}}
    assert imf.cid(plain) == "567384"
    assert imf.cid({"resource": {"primary": {"URL": land + "?cid=abc"}}}) is None
    assert imf.cid({"resource": {"primary": {"URL": land}}}) is None
    assert imf.report_no(land) == "CR/25/116"


def test_find_page_accepts_only_url_ending_cid(monkeypatch):
    hits = json.loads((FIX / "imf_brave_results.json").read_text())["web"]["results"]
    seen = {}

    def fake(q, key, count, goggles, **kw):
        seen["q"], seen["key"] = q, key
        return hits

    monkeypatch.setattr(imf, "brave_search", fake)
    assert imf.find_page("Bolivia", "567384", "k") == PAGE
    assert seen["q"] == "site:imf.org/en/publications/cr 567384 Bolivia" and seen["key"] == "k"
    assert imf.find_page("Bolivia", "999999", "k") is None  # no URL ends -999999


def test_find_page_rejects_lookalike_host(monkeypatch):
    hit = {"url": "https://notimf.org/en/publications/cr/Issues/2025/01/01/bolivia-567384"}
    monkeypatch.setattr(imf, "brave_search", lambda *a, **k: [hit])
    assert imf.find_page("Bolivia", "567384", "k") is None
    hit["url"] = hit["url"].replace("notimf.org", "www.imf.org")
    assert imf.find_page("Bolivia", "567384", "k") == hit["url"]


def test_pdf_href_first_publications_link():
    html = (FIX / "imf_cr_page.html").read_text()
    assert imf.pdf_href(html, PAGE) == "https://www.imf.org/-/media/files/publications/cr/2025/english/1bolea2025002-print-pdf.pdf"
    assert imf.pdf_href("<a href='/-/media/files/other/x.pdf'>x</a>", PAGE) is None


def _run(monkeypatch, tmp_path, pdf=b"%PDF-1.7 body", key="k", brave_hits=None):
    crossref = {"message": {"total-results": 1, "items": [{
        "DOI": "10.5089/9798229000000", "title": ["Bolivia: 2025 Article IV Consultation"], "issued": {"date-parts": [[2025, 6]]},
        "resource": {"primary": {"URL": "https://elibrary.imf.org/view/journals/002/2025/116/002.2025.issue-116-en.xml?cid=567384-com-dsp-crossref"}}}]}}
    page_html = (FIX / "imf_cr_page.html").read_text().encode()
    hits = brave_hits if brave_hits is not None else json.loads((FIX / "imf_brave_results.json").read_text())["web"]["results"]
    gets = []

    def fake_get(url, *a, **kw):
        gets.append(url)
        if url.startswith(imf.API):
            return json.dumps(crossref).encode()
        return page_html if url == PAGE else pdf

    class OpenRobots:
        def allowed(self, url):
            return True

    monkeypatch.setattr(imf, "http_get", fake_get)
    monkeypatch.setattr(imf, "Robots", OpenRobots)
    monkeypatch.setattr(imf, "brave_search", lambda *a, **kw: hits)
    sleeps = []
    monkeypatch.setattr(imf.time, "sleep", sleeps.append)
    if key:
        monkeypatch.setenv("BRAVE_API_KEY", key)
    else:
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    args = argparse.Namespace(countries="BOL", out=str(tmp_path), limit=5, since=None, until=None, page_size=50,
                              delay=1.0, download_delay=0.0, brave_api=None)
    rc = imf.cmd_fetch(args)
    return rc, gets, sleeps


def test_fetch_downloads_pdf_via_page(monkeypatch, tmp_path):
    rc, gets, sleeps = _run(monkeypatch, tmp_path)
    assert rc == 0
    assert gets[1:] == [PAGE, "https://www.imf.org/-/media/files/publications/cr/2025/english/1bolea2025002-print-pdf.pdf"]
    assert 2.0 in sleeps  # download delay is floored at 2 s
    rec = json.loads((tmp_path / "meta.jsonl").read_text())
    assert rec["id"] == "10.5089/9798229000000" and rec["repnb"] == "CR/25/116" and rec["page_url"] == PAGE
    assert (tmp_path / rec["path"]).read_bytes().startswith(b"%PDF")


def test_fetch_skips_without_key_match_or_pdf(monkeypatch, tmp_path, capsys):
    for sub, kw, msg in [("a", {"key": None}, "BRAVE_API_KEY not set"), ("b", {"brave_hits": []}, "no imf.org page ending -567384"),
                         ("c", {"pdf": b"<html>blocked"}, "not a PDF")]:
        d = tmp_path / sub
        rc, gets, _ = _run(monkeypatch, d, **kw)
        assert rc == 0 and msg in capsys.readouterr().err
        assert (d / "meta.jsonl").read_text() == ""
        assert not list((d / "files").iterdir())
    assert gets[-1].endswith(".pdf")  # case c reached the download and discarded the body


def test_issued_date_and_manifest_entry():
    assert imf.issued_date({"issued": {"date-parts": [[2025, 6]]}}) == "2025-06"
    rec = {"id": "10.5089/x.002", "title": "Bolivia", "docty": "Country Report", "country": "Bolivia",
           "date": "2025-06", "repnb": "CR/25/116", "url": "https://elibrary.imf.org/a", "sha256": "ab" * 32}
    e = imf.manifest_entry(rec, "f.pdf")
    assert "id:imf:10.5089/x.002" in e["tags"] and "year:2025" in e["tags"] and "report-no:CR/25/116" in e["tags"]
    assert "iso3:BOL" in e["tags"]
    # IMF type is inferred from Crossref titles: harvester-type + method, never publisher-type or docty
    assert "harvester-type:Country Report" in e["tags"] and "type-method:imf-title-v1" in e["tags"]
    assert not [t for t in e["tags"] if t.startswith(("docty:", "publisher-type:"))]


def test_full_title_joins_crossref_title_and_subtitle():
    item = {"title": ["Canada"], "subtitle": ["2025 Article IV Consultation-Press Release; and Staff Report"]}
    assert imf.full_title(item) == "Canada: 2025 Article IV Consultation-Press Release; and Staff Report"
    assert imf.doc_type(imf.full_title(item)) == "Article IV"
    assert imf.matches_country(imf.full_title(item), "Canada")
    assert imf.full_title({"title": ["Bolivia: 2021 Article IV Consultation"]}) == "Bolivia: 2021 Article IV Consultation"
    assert imf.full_title({"title": ["Kenya"]}) == "Kenya"
    assert imf.full_title({}) == ""


def test_doc_type_of_work_uses_subtitle():
    assert imf.doc_type_of_work({"title": ["Bolivia"], "subtitle": ["2025 Article IV Consultation-Press Release"]}) == "Article IV"
    assert imf.doc_type_of_work({"title": ["Brazil"], "subtitle": ["Selected Issues"]}) == "Selected Issues"
    assert imf.doc_type_of_work({"title": ["Bolivia"]}) == "Country Report"


def test_retype_rewrites_meta_only(monkeypatch, tmp_path):
    works = {
        "10.5089/a": {"title": ["Bolivia"], "subtitle": ["2025 Article IV Consultation"]},
        "10.5089/b": {"title": ["Peru"]},
    }
    recs = [{"id": d, "docty": "Country Report", "title": works[d]["title"][0], "sha256": "x"} for d in works]
    recs[1]["docty"] = "Selected Issues"  # already typed; Crossref has no subtitle, so it must stay
    recs.append({"id": "10.5089/c", "docty": "Country Report", "title": "Chile", "sha256": "y"})
    meta = tmp_path / "meta.jsonl"
    meta.write_text("".join(json.dumps(r) + "\n" for r in recs))
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "f.pdf").write_bytes(b"%PDF")

    def fake_get(url, *a, **kw):
        doi = url[len(imf.API) + 1:]
        if doi not in works:
            raise RuntimeError("HTTP 404")
        return json.dumps({"message": works[doi]}).encode()

    monkeypatch.setattr(imf, "http_get", fake_get)
    monkeypatch.setattr(imf.time, "sleep", lambda s: None)
    args = argparse.Namespace(out=str(tmp_path), delay=0, dry_run=True)
    assert imf.cmd_retype(args) == 0
    assert json.loads(meta.read_text().splitlines()[0])["docty"] == "Country Report"  # dry run
    args.dry_run = False
    assert imf.cmd_retype(args) == 0
    out = [json.loads(l) for l in meta.read_text().splitlines()]
    assert [r["docty"] for r in out] == ["Article IV", "Selected Issues", "Country Report"]  # failed lookup keeps record
    assert out[0]["sha256"] == "x" and not list(tmp_path.glob("*.tmp"))
    assert (tmp_path / "files" / "f.pdf").read_bytes() == b"%PDF"
