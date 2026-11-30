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
