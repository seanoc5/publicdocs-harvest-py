import argparse
import json
from pathlib import Path

from publicdocs_harvest.http import HttpError
from publicdocs_harvest.items import load_items
from publicdocs_harvest.sources import get_source, govinfo

FIXTURE = Path(__file__).parent / "fixtures" / "govinfo_crpt_page.json"


def page():
    return json.loads(FIXTURE.read_text())


def test_registered():
    assert get_source("govinfo") is govinfo


def test_parse_page():
    pkgs, nxt = govinfo.parse_page(page())
    assert [p["packageId"] for p in pkgs] == ["CRPT-119hrpt879", "CRPT-119srpt12"]
    assert nxt.endswith("offsetMark=ABC&pageSize=2")
    assert govinfo.parse_page({"packages": []}) == ([], None)


def test_manifest_entry_tags():
    pkg = page()["packages"][0]
    rec = govinfo.record_for(pkg, "CRPT", "files/x.pdf", b"%PDF-1.4 x")
    entry = govinfo.manifest_entry(rec, "x.pdf")
    assert rec["id"] == "CRPT-119hrpt879"
    assert entry["path"] == "x.pdf" and entry["provenance"] == "third-party"
    assert entry["tags"] == [
        "source:govinfo", "id:govinfo:CRPT-119hrpt879", "govinfo-id:CRPT-119hrpt879", "collection:CRPT", "publisher-type:HRPT", "year:2026",
        "url:https://www.govinfo.gov/app/details/CRPT-119hrpt879",
    ]


def fake_http(monkeypatch, calls, fail_pdf=None):
    fail_pdf = fail_pdf or {}
    def get(url, timeout=120, headers=None, retry_429=True, **kw):
        assert retry_429 is False
        calls.append((url, headers["X-Api-Key"]))
        if "/collections/" in url:  # fixture page first, then an empty one (the fixture's nextPage)
            return FIXTURE.read_bytes() if "offsetMark=*" in url else b'{"packages": []}'
        pid = url.split("/packages/")[1].split("/")[0]
        if url.endswith("/summary"):
            return json.dumps({"packageId": pid, "docClass": "SRPT", "congress": "119", "title": f"T {pid}"}).encode()
        if pid in fail_pdf:
            raise fail_pdf[pid]
        return b"%PDF-1.4 " + pid.encode()
    monkeypatch.setattr(govinfo, "get", get)
    monkeypatch.setattr(govinfo, "Robots", lambda: type("R", (), {"allowed": lambda self, u: True})())


def args(out, limit=10):
    return argparse.Namespace(out=str(out), limit=limit, collection="CRPT", since=govinfo.DEFAULT_SINCE,
                              page_size=2, delay=0)


def test_fetch_resume_and_demo_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GOVINFO_API_KEY", raising=False)
    calls = []
    fake_http(monkeypatch, calls)
    assert govinfo.cmd_fetch(args(tmp_path, limit=1)) == 0
    assert "DEMO_KEY" in capsys.readouterr().err
    assert {k for _, k in calls} == {"DEMO_KEY"}
    lines = (tmp_path / "meta.jsonl").read_text().splitlines()
    assert [json.loads(x)["id"] for x in lines] == ["CRPT-119hrpt879"]

    calls.clear()
    assert govinfo.cmd_fetch(args(tmp_path, limit=1)) == 0  # resume: first doc skipped, second fetched
    ids = [json.loads(x)["id"] for x in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert ids == ["CRPT-119hrpt879", "CRPT-119srpt12"]
    pdf_calls = [u for u, _ in calls if u.endswith("/pdf")]
    assert pdf_calls == ["https://api.govinfo.gov/packages/CRPT-119srpt12/pdf"]


def test_dropped_connection_skips_document(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GOVINFO_API_KEY", "k")
    fake_http(monkeypatch, [], fail_pdf={"CRPT-119hrpt879": RuntimeError("GET failed after 3 attempts: reset")})
    assert govinfo.cmd_fetch(args(tmp_path)) == 0
    assert "skip CRPT-119hrpt879" in capsys.readouterr().err
    ids = [json.loads(x)["id"] for x in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert ids == ["CRPT-119srpt12"]


def test_shared_get_retries_dropped_reads(monkeypatch):
    from publicdocs_harvest import http
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    seq = [ConnectionResetError("reset"), http_client_incomplete(), b"ok"]

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            v = seq.pop(0)
            if isinstance(v, Exception):
                raise v
            return v
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda req, timeout: Resp())
    assert http.get("http://x.test/a", headers={"X-Api-Key": "k"}) == b"ok"


def http_client_incomplete():
    import http.client

    return http.client.IncompleteRead(b"x")


def test_rate_limit_stops_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVINFO_API_KEY", "k")

    def get(url, timeout=120, headers=None, retry_429=True, **kw):
        if "/collections/" in url:
            return FIXTURE.read_bytes()
        raise HttpError(429, "over quota", url)
    monkeypatch.setattr(govinfo, "get", get)
    monkeypatch.setattr(govinfo, "Robots", lambda: type("R", (), {"allowed": lambda self, u: True})())
    assert govinfo.cmd_fetch(args(tmp_path)) == 0
    assert (tmp_path / "meta.jsonl").read_text() == ""


def test_send_dry_run_loads_folder(tmp_path):
    import hashlib
    (tmp_path / "files").mkdir()
    body = b"%PDF-1.4 g"
    rel = "files/govinfo-CRPT-119hrpt879-x.pdf"
    (tmp_path / rel).write_bytes(body)
    rec = govinfo.record_for(page()["packages"][0], "CRPT", rel, body)
    assert rec["sha256"] == hashlib.sha256(body).hexdigest()
    (tmp_path / "meta.jsonl").write_text(json.dumps(rec) + "\n")
    items = load_items(tmp_path, "govinfo")
    assert [i.id for i in items] == ["govinfo:CRPT-119hrpt879"]
    assert "source:govinfo" in items[0].tags


def search_page(ids, mark):
    return json.dumps({"offsetMark": mark, "results": [
        {"packageId": i, "granuleId": "g", "title": f"T {i}", "dateIssued": "2026-01-02", "collectionCode": "CRPT", "lastModified": "2026-01-03T00:00:00Z"}
        for i in ids]}).encode()


def test_search_body():
    b = govinfo.search_body("Bolivia", "CRPT", "2023-01-01T00:00:00Z", 20, "*")
    assert b["query"] == "(Bolivia) AND collection:(CRPT) AND publishdate:range(2023-01-01,)"
    assert b["offsetMark"] == "*" and b["pageSize"] == 20


def test_fetch_query_paginates_and_stops_at_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVINFO_API_KEY", "K")
    bodies = []
    pages = {"*": search_page(["CRPT-1", "CRPT-1", "CRPT-2"], "M2"), "M2": search_page(["CRPT-3", "CRPT-4"], "M3")}
    def post(url, data, headers, timeout=300, retries=3):
        assert url == "https://api.govinfo.gov/search" and headers["X-Api-Key"] == "K"
        body = json.loads(data)
        bodies.append(body)
        return pages[body["offsetMark"]]
    calls = []
    fake_http(monkeypatch, calls)
    monkeypatch.setattr(govinfo, "post", post)
    a = args(tmp_path, limit=3)
    a.query = "Bolivia"
    assert govinfo.cmd_fetch(a) == 0
    assert [b["offsetMark"] for b in bodies] == ["*", "M2"]
    assert all("Bolivia" in b["query"] and "CRPT" in b["query"] and "2023-01-01" in b["query"] for b in bodies)
    ids = [json.loads(l)["id"] for l in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert ids == ["CRPT-1", "CRPT-2", "CRPT-3"]
    assert not any("/collections/" in u for u, _ in calls)
    recs = [json.loads(l) for l in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert all(r["docty"] == "SRPT" and r["congress"] == "119" for r in recs)
    assert all(r["date"] == "2026-01-02" for r in recs)
    assert [u for u, _ in calls if u.endswith("/summary")] == [f"https://api.govinfo.gov/packages/{i}/summary" for i in ids]


def test_search_uses_single_attempt(monkeypatch):
    seen = {}
    def post(url, data, headers, timeout=300, retries=3):
        seen["retries"] = retries
        raise HttpError(429, "over quota", url)
    monkeypatch.setattr(govinfo, "post", post)
    try:
        govinfo.api_search({}, "K")
    except govinfo.RateLimited:
        pass
    else:
        raise AssertionError("expected RateLimited")
    assert seen["retries"] == 1


def test_summary_429_skips_pdf_download(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVINFO_API_KEY", "K")
    calls = []

    def get(url, timeout=120, headers=None, retry_429=True, **kw):
        calls.append(url)
        if url.endswith("/summary"):
            raise HttpError(429, "over quota", url)
        return b"%PDF-1.4 x"
    monkeypatch.setattr(govinfo, "get", get)
    monkeypatch.setattr(govinfo, "post", lambda url, data, headers, timeout=300, retries=3: search_page(["CRPT-1"], "M2"))
    monkeypatch.setattr(govinfo, "Robots", lambda: type("R", (), {"allowed": lambda self, u: True})())
    a = args(tmp_path)
    a.query = "Bolivia"
    assert govinfo.cmd_fetch(a) == 0
    assert calls == ["https://api.govinfo.gov/packages/CRPT-1/summary"]
    assert (tmp_path / "meta.jsonl").read_text() == ""
