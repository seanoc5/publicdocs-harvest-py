import json
import time

from publicdocs_harvest.sources.worldbank import manifest_entry


def test_manifest_entry_tags_and_title():
    rec = {
        "id": "123",
        "topic": "natural capital",
        "docty": "Policy Note",
        "country": "Kenya",
        "date": "2024-05-01T00:00:00Z",
        "url": "https://documents.worldbank.org/x",
        "title": "  A   Note\non Wealth ",
        "sha256": "ab" * 32,
    }
    entry = manifest_entry(rec, "files/wb-123.pdf")
    assert entry["path"] == "files/wb-123.pdf"
    assert entry["title"] == "A Note on Wealth"
    assert entry["provenance"] == "third-party"
    assert "source:worldbank" in entry["tags"]
    assert "year:2024" in entry["tags"]
    assert "country:Kenya" in entry["tags"]
    # World Bank supplies docty itself: publisher-type only, no harvester-type, no plain docty
    assert "publisher-type:Policy Note" in entry["tags"]
    assert not [t for t in entry["tags"] if t.startswith(("docty:", "harvester-type:", "type-method:"))]


def test_get_404_not_retried(fake_server, monkeypatch):
    import pytest

    from publicdocs_harvest import http

    base, calls, _state = fake_server
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    with pytest.raises(http.HttpError) as ei:
        http.get(base + "/missing")
    assert ei.value.status == 404
    assert len(calls) == 1


def test_get_retries_503_then_succeeds(monkeypatch):
    import io
    import urllib.error

    from publicdocs_harvest import http

    seen = []

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(req, timeout):
        seen.append(req.get_header("User-agent"))
        if len(seen) == 1:
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b"busy"))
        return R(b"ok")

    sleeps = []
    monkeypatch.setattr(http.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(http.time, "sleep", sleeps.append)
    assert http.get("http://x.test/a") == b"ok"
    assert len(seen) == 2 and sleeps == [2]
    assert seen[0] == http.USER_AGENT


def _capture_urls(monkeypatch):
    from publicdocs_harvest.sources import worldbank

    urls = []

    def fake_get(url, **kw):
        urls.append(url)
        return b'{"documents": {}}'

    monkeypatch.setattr(worldbank, "http_get", fake_get)
    return worldbank, urls


def test_doc_types_override_sent_to_api(monkeypatch, tmp_path):
    worldbank, urls = _capture_urls(monkeypatch)
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    import sys

    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "x",
                                      "--doc-types", "Policy Note, Brief"])
    worldbank.main()
    assert urls and "docty_exact=Policy+Note^Brief" in urls[0]


def test_default_doc_types_unchanged(monkeypatch, tmp_path):
    worldbank, urls = _capture_urls(monkeypatch)
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    import sys

    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "x"])
    worldbank.main()
    assert "^".join(worldbank.DEFAULT_DOC_TYPES).replace(" ", "+") in urls[0]


def test_list_doc_types_prints_defaults(monkeypatch, capsys):
    import sys

    from publicdocs_harvest.sources import worldbank

    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--list-doc-types"])
    assert worldbank.main() == 0
    assert capsys.readouterr().out.split("\n")[:-1] == worldbank.DEFAULT_DOC_TYPES


def test_fetch_skips_file_disallowed_by_robots(monkeypatch, tmp_path, capsys):
    import sys

    from publicdocs_harvest import robots
    from publicdocs_harvest.sources import worldbank

    docs = {"total": 2, "documents": {
        "a": {"id": "1", "display_title": "Blocked", "pdfurl": "https://blocked.example/a.pdf"},
        "b": {"id": "2", "display_title": "Fine", "pdfurl": "https://ok.example/b.pdf"}}}
    monkeypatch.setattr(worldbank, "api_page", lambda *a, **k: docs)
    monkeypatch.setattr(robots.Robots, "allowed", lambda self, url: "blocked" not in url)
    got = []
    monkeypatch.setattr(worldbank, "http_get", lambda url, *a, **k: got.append(url) or b"%PDF-1.4 x")
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "x"])
    worldbank.main()
    assert got == ["https://ok.example/b.pdf"]
    assert "skip (robots.txt): https://blocked.example/a.pdf" in capsys.readouterr().err
    assert '"id": "2"' in (tmp_path / "meta.jsonl").read_text()
    assert '"id": "1"' not in (tmp_path / "meta.jsonl").read_text()


def _wb(country):
    rec = {"id": "9", "topic": "t", "country": country, "sha256": "ab" * 32}
    return manifest_entry(rec, "files/x.pdf")["tags"]


def test_id_tag_and_iso3_single():
    tags = _wb("Bolivia")
    assert "id:worldbank:9" in tags
    assert "country:Bolivia" in tags and "iso3:BOL" in tags


def test_iso3_region_and_unknown_get_no_tag():
    for value in ("Africa", "World", "Atlantis"):
        tags = _wb(value)
        assert f"country:{value}" in tags
        assert not [t for t in tags if t.startswith("iso3:")]


def test_iso3_multiple_and_comma_names():
    assert [t for t in _wb("Brazil,India") if t.startswith("iso3:")] == ["iso3:BRA", "iso3:IND"]
    assert [t for t in _wb("Brazil; India, Africa") if t.startswith("iso3:")] == ["iso3:BRA", "iso3:IND"]
    got = [t for t in _wb("Korea, Republic of, Egypt, Arab Republic of, Kenya") if t.startswith("iso3:")]
    assert got == ["iso3:KOR", "iso3:EGY", "iso3:KEN"]


def test_no_country_no_iso3():
    assert not [t for t in _wb(None) if t.startswith(("iso3:", "country:"))]


def test_bare_congo_is_ambiguous_no_tag():
    assert not [t for t in _wb("Congo") if t.startswith("iso3:")]


def _run_fetch(monkeypatch, tmp_path, *extra):
    import sys

    worldbank, urls = _capture_urls(monkeypatch)
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "x", *extra])
    return worldbank.main(), urls


def test_country_and_date_filters_in_query(monkeypatch, tmp_path):
    import urllib.parse

    rc, urls = _run_fetch(monkeypatch, tmp_path, "--countries", "BOL", "--since", "2020-01-01", "--until", "2023-12-31")
    assert rc == 0 and len(urls) == 1
    q = urllib.parse.parse_qs(urllib.parse.urlparse(urls[0]).query)
    assert q["count_exact"] == ["Bolivia"]
    assert q["strdate"] == ["2020-01-01"] and q["enddate"] == ["2023-12-31"]


def test_no_new_options_no_new_params(monkeypatch, tmp_path):
    _rc, urls = _run_fetch(monkeypatch, tmp_path)
    assert "count_exact" not in urls[0] and "enddate" not in urls[0]


def test_one_query_per_country_and_limit_is_per_country(monkeypatch, tmp_path):
    from publicdocs_harvest.sources import worldbank

    seen_countries = []

    def fake_page(topic, doc_types, offset, rows, since, until=None, country=None, lang=None):
        seen_countries.append(country)
        docs = {f"d{i}": {"id": f"{country}-{i}", "display_title": "T", "pdfurl": f"https://ok.example/{country}{i}.pdf"}
                for i in range(3)}
        return {"total": 3, "documents": docs}

    monkeypatch.setattr(worldbank, "api_page", fake_page)
    monkeypatch.setattr(worldbank, "http_get", lambda url, *a, **k: b"%PDF-1.4 x")
    monkeypatch.setattr(worldbank.Robots, "allowed", lambda self, url: True)
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    import sys

    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "x",
                                      "--countries", "BOL,BRA", "--limit", "2"])
    assert worldbank.main() == 0
    assert seen_countries == ["Bolivia", "Brazil"]
    ids = [json.loads(l)["id"] for l in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert ids == ["Bolivia-0", "Bolivia-1", "Brazil-0", "Brazil-1"]


def test_unknown_iso3_errors_before_any_request(monkeypatch, tmp_path, capsys):
    rc, urls = _run_fetch(monkeypatch, tmp_path, "--countries", "BOL,ZZZ")
    assert rc == 2 and urls == []
    assert "unknown ISO3 country code: 'ZZZ'" in capsys.readouterr().err


# --- cmd_fetch, offline -------------------------------------------------------------------

def _fetch_env(monkeypatch, tmp_path, pages, bodies, *extra, topics="x"):
    """Run `fetch` with api_page/http_get faked. pages: {(topic, country): [doc,...]} (one page);
    bodies: {url: bytes | Exception}. Returns (rc, requested urls, meta records)."""
    import sys

    from publicdocs_harvest.sources import worldbank

    def fake_page(topic, doc_types, offset, rows, since, until=None, country=None, lang=None):
        docs = pages.get((topic, country)) or pages.get(topic, [])
        return {"total": len(docs), "documents": {f"k{i}": d for i, d in enumerate(docs[offset:offset + rows])}}

    got = []

    def fake_get(url, *a, **k):
        got.append(url)
        b = bodies[url]
        if isinstance(b, Exception):
            raise b
        return b

    monkeypatch.setattr(worldbank, "api_page", fake_page)
    monkeypatch.setattr(worldbank, "http_get", fake_get)
    monkeypatch.setattr(worldbank.Robots, "allowed", lambda self, url: True)
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", topics, *extra])
    rc = worldbank.main()
    mp = tmp_path / "meta.jsonl"
    recs = [json.loads(l) for l in mp.read_text().splitlines()] if mp.exists() else []
    return rc, got, recs


def test_resume_skips_id_already_in_meta(monkeypatch, tmp_path):
    (tmp_path / "meta.jsonl").write_text(json.dumps({"id": "1", "path": "files/old.pdf"}) + "\n")
    pages = {"x": [{"id": "1", "display_title": "Old", "pdfurl": "https://h/1.pdf"},
                   {"id": "2", "display_title": "New", "pdfurl": "https://h/2.pdf"}]}
    _rc, got, recs = _fetch_env(monkeypatch, tmp_path, pages, {"https://h/2.pdf": b"%PDF-2"})
    assert got == ["https://h/2.pdf"]
    assert [r["id"] for r in recs] == ["1", "2"]


def test_non_pdf_body_falls_back_to_txt(monkeypatch, tmp_path):
    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "https://h/1.pdf", "txturl": "https://h/1.txt"}]}
    bodies = {"https://h/1.pdf": b"<html>error</html>", "https://h/1.txt": b"plain text"}
    _rc, got, recs = _fetch_env(monkeypatch, tmp_path, pages, bodies)
    assert got == ["https://h/1.pdf", "https://h/1.txt"]
    assert len(recs) == 1 and recs[0]["fallback"] == "txt"
    assert recs[0]["path"].endswith(".txt") and recs[0]["source_url"] == "https://h/1.txt"
    assert (tmp_path / recs[0]["path"]).read_bytes() == b"plain text"


def test_pdf_download_error_falls_back_to_txt(monkeypatch, tmp_path):
    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "https://h/1.pdf", "txturl": "https://h/1.txt"}]}
    bodies = {"https://h/1.pdf": RuntimeError("HTTP 404"), "https://h/1.txt": b"t"}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, bodies)
    assert recs[0]["fallback"] == "txt"


def test_valid_pdf_has_no_fallback_marker(monkeypatch, tmp_path):
    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "https://h/1.pdf", "txturl": "https://h/1.txt"}]}
    _rc, got, recs = _fetch_env(monkeypatch, tmp_path, pages, {"https://h/1.pdf": b"%PDF-1"})
    assert got == ["https://h/1.pdf"] and "fallback" not in recs[0]


def test_non_pdf_body_without_txturl_is_skipped(monkeypatch, tmp_path, capsys):
    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "https://h/1.pdf"}]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, {"https://h/1.pdf": b"<html>"})
    assert recs == [] and "not a PDF" in capsys.readouterr().err
    assert not list((tmp_path / "files").iterdir())


def test_both_renditions_unusable_is_skipped(monkeypatch, tmp_path):
    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "https://h/1.pdf", "txturl": "https://h/1.txt"}]}
    bodies = {"https://h/1.pdf": b"<html>", "https://h/1.txt": RuntimeError("HTTP 500")}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, bodies)
    assert recs == []


def test_fallback_txt_respects_robots(monkeypatch, tmp_path, capsys):
    from publicdocs_harvest.sources import worldbank

    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "https://h/1.pdf", "txturl": "https://blocked/1.txt"}]}
    bodies = {"https://h/1.pdf": b"<html>"}
    monkeypatch.setattr(worldbank.Robots, "allowed", lambda self, url: "blocked" not in url)
    # _fetch_env re-patches allowed; wrap by patching after via a body dict miss -> KeyError if fetched
    import sys

    monkeypatch.setattr(worldbank, "api_page", lambda *a, **k: {"total": 1, "documents": {"a": pages["x"][0]}})
    got = []
    monkeypatch.setattr(worldbank, "http_get", lambda url, *a, **k: got.append(url) or bodies[url])
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "x"])
    worldbank.main()
    assert got == ["https://h/1.pdf"]
    assert "skip (robots.txt): https://blocked/1.txt" in capsys.readouterr().err
    assert not (tmp_path / "meta.jsonl").read_text()


def test_txt_only_record_downloads_txt(monkeypatch, tmp_path):
    pages = {"x": [{"id": "1", "display_title": "Doc", "txturl": "https://h/1.txt"}]}
    _rc, got, recs = _fetch_env(monkeypatch, tmp_path, pages, {"https://h/1.txt": b"words"})
    assert got == ["https://h/1.txt"]
    assert recs[0]["path"].endswith(".txt") and "fallback" not in recs[0]


def test_limit_round_robins_across_topics_page_by_page(monkeypatch, tmp_path):
    pages = {"a": [{"id": f"a{i}", "display_title": "A", "pdfurl": f"https://h/a{i}.pdf"} for i in range(3)],
             "b": [{"id": f"b{i}", "display_title": "B", "pdfurl": f"https://h/b{i}.pdf"} for i in range(3)]}
    bodies = {u: b"%PDF-1" for p in pages.values() for u in (d["pdfurl"] for d in p)}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, bodies, "--limit", "2", "--page-size", "1", topics="a,b")
    assert [r["topic"] for r in recs] == ["a", "b"]
    assert [r["id"] for r in recs] == ["a0", "b0"]


def test_http_urls_rewritten_to_https(monkeypatch, tmp_path):
    pages = {"x": [{"id": "1", "display_title": "Doc", "pdfurl": "http://h/1.pdf", "url": "http://h/landing"}]}
    _rc, got, recs = _fetch_env(monkeypatch, tmp_path, pages, {"https://h/1.pdf": b"%PDF-1"})
    assert got == ["https://h/1.pdf"]
    assert recs[0]["source_url"] == "https://h/1.pdf" and recs[0]["url"] == "https://h/landing"


def _qs(url):
    import urllib.parse

    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


def test_since_alone_gets_end_date_so_newest_come_first(monkeypatch, tmp_path):
    # A1: the API treats a lone strdate as "that year only"; an end date (today) fixes it.
    _rc, urls = _run_fetch(monkeypatch, tmp_path, "--since", "2021-01-01")
    q = _qs(urls[0])
    assert q["strdate"] == ["2021-01-01"] and q["enddate"] == [time.strftime("%Y-%m-%d")]
    assert q["srt"] == ["docdt"] and q["order"] == ["desc"]


def test_empty_topics_drops_qterm(monkeypatch, tmp_path):
    # A2
    import sys

    worldbank, urls = _capture_urls(monkeypatch)
    monkeypatch.setattr(worldbank.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--out", str(tmp_path), "--topics", "",
                                      "--countries", "SUR"])
    assert worldbank.main() == 0
    assert len(urls) == 1 and "qterm" not in _qs(urls[0])


def test_no_topic_record_has_empty_topic_and_no_topic_tag(monkeypatch, tmp_path):
    doc = {"id": "5", "display_title": "T", "pdfurl": "https://x.example/a.pdf", "lang": "English"}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, {None: [doc]}, {"https://x.example/a.pdf": b"%PDF-1"},
                                 topics="")
    assert recs[0]["topic"] == ""
    from publicdocs_harvest.sources.worldbank import manifest_entry

    tags = manifest_entry({**recs[0]}, "files/x.pdf")["tags"]
    assert not any(t.startswith("topic:") for t in tags)


def test_preset_country_reports_sent_and_listed(monkeypatch, tmp_path, capsys):
    # A3
    import sys

    _rc, urls = _run_fetch(monkeypatch, tmp_path, "--preset", "country-reports")
    from publicdocs_harvest.sources import worldbank

    want = "^".join(worldbank.PRESETS["country-reports"]).replace(" ", "+")
    assert f"docty_exact={want}" in urls[0]
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["wb", "fetch", "--list-doc-types", "--preset", "country-reports"])
    assert worldbank.main() == 0
    assert capsys.readouterr().out.split("\n")[:-1] == worldbank.PRESETS["country-reports"]


def test_doc_types_overrides_preset(monkeypatch, tmp_path):
    _rc, urls = _run_fetch(monkeypatch, tmp_path, "--preset", "country-reports", "--doc-types", "Brief")
    assert _qs(urls[0])["docty_exact"] == ["Brief"]


def test_lang_default_english_any_drops_filter_other_passes_through(monkeypatch, tmp_path):
    # A4
    _rc, urls = _run_fetch(monkeypatch, tmp_path)
    assert _qs(urls[0])["lang_exact"] == ["English"]
    _rc, urls = _run_fetch(monkeypatch, tmp_path, "--lang", "any")
    assert "lang_exact" not in urls[0]
    _rc, urls = _run_fetch(monkeypatch, tmp_path, "--lang", "Portuguese")
    assert _qs(urls[0])["lang_exact"] == ["Portuguese"]


def test_lang_recorded_in_meta_and_tag(monkeypatch, tmp_path):
    from publicdocs_harvest.sources.worldbank import manifest_entry

    doc = {"id": "7", "display_title": "Open Brazil", "pdfurl": "https://x.example/a.pdf", "lang": "Portuguese"}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, {"x": [doc]}, {"https://x.example/a.pdf": b"%PDF-1"},
                                 "--lang", "any")
    assert recs[0]["lang"] == "Portuguese"
    assert "lang:Portuguese" in manifest_entry(recs[0], "files/x.pdf")["tags"]


# --- #35: two distinct reports per country -------------------------------------------------

def _doc(i, title, country="Kenya", docdt=None):
    d = {"id": str(i), "display_title": title, "count": country, "pdfurl": f"https://h/{i}.pdf"}
    if docdt:
        d["docdt"] = docdt
    return d


def _bodies(**sizes):
    return {f"https://h/{i}.pdf": b"%PDF" + b"x" * n for i, n in sizes.items()}


def test_stem_normalisation():
    from publicdocs_harvest.sources.worldbank import title_stem

    assert title_stem("Kenya  PEA 2023 : Annex 1") == "kenya pea 2023"
    assert title_stem("KENYA PEA 2023") == "kenya pea 2023"


def test_preset_skips_same_report_across_pages_and_logs(monkeypatch, tmp_path, capsys):
    # C1 + C3: second part of the same report is skipped, the next distinct report is taken.
    pages = {"x": [_doc(1, "Kenya PEA 2023 : Part A"), _doc(2, "Kenya PEA 2023 : Part B"),
                   _doc(3, "Kenya CPF 2024")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 9, "3": 5}),
                                 "--preset", "country-reports", "--limit", "2", "--page-size", "1")
    assert [r["id"] for r in recs] == ["1", "3"]
    assert "skip 2: same report as 1" in capsys.readouterr().err


def test_preset_same_stem_on_one_page_prefers_largest(monkeypatch, tmp_path, capsys):
    # C2 tail: both hits are on one page; the bigger file wins.
    pages = {"x": [_doc(1, "Kenya PEA 2023"), _doc(2, "Kenya PEA 2023")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 50}),
                                 "--preset", "country-reports")
    assert [r["id"] for r in recs] == ["2"]
    assert "skip 1: same report as 2" in capsys.readouterr().err


def test_preset_respects_reports_already_in_meta(monkeypatch, tmp_path, capsys):
    (tmp_path / "meta.jsonl").write_text(
        json.dumps({"id": "9", "path": "files/o.pdf", "title": "Kenya PEA 2023", "country": "Kenya"}) + "\n")
    pages = {"x": [_doc(1, "Kenya PEA 2023 : Annex"), _doc(2, "Other")]}
    _rc, got, _recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 5}),
                                "--preset", "country-reports")
    assert got == ["https://h/2.pdf"]
    assert "skip 1: same report as 9" in capsys.readouterr().err


def test_preset_same_stem_same_date_is_one_report(monkeypatch, tmp_path, capsys):
    pages = {"x": [_doc(1, "Kenya Economic Update : Part A", docdt="2023-12-01T00:00:00Z"),
                   _doc(2, "Kenya Economic Update : Part B", docdt="2023-12-01T00:00:00Z")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 9}),
                                 "--preset", "country-reports")
    assert [r["id"] for r in recs] == ["2"]
    assert "skip 1: same report as 2" in capsys.readouterr().err


def test_preset_same_stem_different_dates_are_both_kept(monkeypatch, tmp_path):
    # Editions of a series share a stem but not a date.
    pages = {"x": [_doc(1, "Kenya Economic Update : Navigating Headwinds", docdt="2023-12-01T00:00:00Z"),
                   _doc(2, "Kenya Economic Update : Securing Growth", docdt="2024-06-10T00:00:00Z")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 5}),
                                 "--preset", "country-reports")
    assert [r["id"] for r in recs] == ["1", "2"]


def test_preset_new_edition_not_blocked_by_meta(monkeypatch, tmp_path):
    (tmp_path / "meta.jsonl").write_text(json.dumps(
        {"id": "9", "path": "files/o.pdf", "title": "Kenya Economic Update : Old", "country": "Kenya",
         "date": "2023-12-01"}) + "\n")
    pages = {"x": [_doc(1, "Kenya Economic Update : New", docdt="2024-06-10T00:00:00Z"),
                   _doc(2, "Kenya Economic Update : Old Annex", docdt="2023-12-01T00:00:00Z")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 5}),
                                 "--preset", "country-reports")
    # 1 (new edition, new date) is kept; 2 shares the held edition's date and is skipped.
    assert [r["id"] for r in recs] == ["9", "1"]
    assert _got == ["https://h/1.pdf"]


def test_same_title_other_country_is_kept(monkeypatch, tmp_path):
    pages = {"x": [_doc(1, "Poverty Assessment", "Kenya"), _doc(2, "Poverty Assessment", "Peru")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 5}),
                                 "--preset", "country-reports")
    assert [r["id"] for r in recs] == ["1", "2"]


def test_preset_skips_parts_and_notices_unless_keep_parts(monkeypatch, tmp_path, capsys):
    titles = ["SCD Information Notice", "CPF Annex 2", "Concept Note: X", "AIDE MEMOIRE Y", "Real Report"]
    pages = {"x": [_doc(i, t) for i, t in enumerate(titles, 1)]}
    bodies = _bodies(**{str(i): 5 for i in range(1, 6)})
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, bodies, "--preset", "country-reports")
    assert [r["id"] for r in recs] == ["5"]
    assert capsys.readouterr().err.count("part/notice") == 4
    out2 = tmp_path / "k"
    out2.mkdir()
    _rc, _got, recs = _fetch_env(monkeypatch, out2, pages, bodies, "--preset", "country-reports", "--keep-parts")
    assert len(recs) == 5


def test_without_preset_nothing_is_filtered(monkeypatch, tmp_path):
    pages = {"x": [_doc(1, "Kenya PEA"), _doc(2, "Kenya PEA : Annex 1"), _doc(3, "Information Notice")]}
    _rc, _got, recs = _fetch_env(monkeypatch, tmp_path, pages, _bodies(**{"1": 5, "2": 5, "3": 5}))
    assert [r["id"] for r in recs] == ["1", "2", "3"]
