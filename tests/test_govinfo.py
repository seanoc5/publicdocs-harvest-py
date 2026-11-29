import argparse
import json
from pathlib import Path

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
        "source:govinfo", "govinfo-id:CRPT-119hrpt879", "collection:CRPT", "docty:HRPT", "year:2026",
        "url:https://www.govinfo.gov/app/details/CRPT-119hrpt879",
    ]


def fake_http(monkeypatch, calls, fail_pdf=()):
    def get(url, key, timeout=120):
        calls.append((url, key))
        if "/collections/" in url:  # fixture page first, then an empty one (the fixture's nextPage)
            return FIXTURE.read_bytes() if "offsetMark=*" in url else b'{"packages": []}'
        pid = url.split("/packages/")[1].split("/")[0]
        if pid in fail_pdf:
            raise RuntimeError("HTTP 404")
        return b"%PDF-1.4 " + pid.encode()
    monkeypatch.setattr(govinfo, "http_get", get)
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


def test_rate_limit_stops_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVINFO_API_KEY", "k")

    def get(url, key, timeout=120):
        if "/collections/" in url:
            return FIXTURE.read_bytes()
        raise govinfo.RateLimited("429")
    monkeypatch.setattr(govinfo, "http_get", get)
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
