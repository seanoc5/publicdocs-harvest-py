import email
import io
import json
import sys
import urllib.parse
import zipfile
from unittest.mock import Mock

import pytest

from publicdocs_harvest.bundle import plan_parts
from publicdocs_harvest.http import HttpError
from publicdocs_harvest.items import load_items
from publicdocs_harvest.send.base import BatchLimits, Sender
from publicdocs_harvest.send.cli import main, make_sender, run


def test_items_have_stable_ids(wb_folder):
    items = load_items(wb_folder, "worldbank")
    assert [i.id for i in items] == ["worldbank:1", "worldbank:2"]
    assert items[0].entry["id"] == "worldbank:1"
    assert items[0].entry["path"] == "wb-1-doc.pdf"


def test_plan_parts_respects_bytes_and_items(wb_folder):
    items = load_items(wb_folder, "worldbank")
    assert len(plan_parts(items, max_bytes=10**6)) == 1
    assert len(plan_parts(items, max_bytes=10**6, max_items=1)) == 2
    assert len(plan_parts(items, max_bytes=1)) == 2  # each oversized item still gets its own part


@pytest.fixture
def sender():
    sender = Mock(spec=Sender, limits=BatchLimits(max_items=1))
    sender.send_batch.return_value = [{}]
    return sender


def test_finish_once_after_multiple_batches_and_never_on_resend(wb_folder, sender):
    assert run(wb_folder, "worldbank", "s", sender) == 0
    assert sender.send_batch.call_count == 2
    sender.finish.assert_called_once_with()

    sender.reset_mock()
    assert run(wb_folder, "worldbank", "s", sender) == 0
    sender.send_batch.assert_not_called()
    sender.finish.assert_not_called()


@pytest.mark.parametrize("limit", [0, -1])
def test_run_rejects_nonpositive_limit_before_sending(wb_folder, sender, limit):
    with pytest.raises(ValueError, match="limit must be positive"):
        run(wb_folder, "worldbank", "s", sender, limit=limit)
    sender.send_batch.assert_not_called()
    sender.finish.assert_not_called()


@pytest.mark.parametrize("limit", ["0", "-1"])
def test_cli_rejects_nonpositive_limit_before_reading_config(monkeypatch, capsys, limit):
    args = ["publicdocs-send", "--out", ".", "--source", "worldbank", "--config", "missing.toml", "--target", "s"]
    monkeypatch.setattr(sys, "argv", [*args, "--limit", limit])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "--limit must be positive" in capsys.readouterr().err


def test_solr_sender_posts_each_file_and_ledger_skips_resend(wb_folder, fake_server):
    url, calls, _ = fake_server
    sender = make_sender({"type": "solr", "url": url + "/solr/docs"})
    assert run(wb_folder, "worldbank", "s", sender) == 0
    assert len(calls) == 2
    q = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["path"]).query)
    assert calls[0]["path"].startswith("/solr/docs/update/extract?")
    assert q["literal.id"] == ["worldbank:1"]
    assert q["literal.url_s"] == ["https://example.org/1"]
    assert "country:Kenya" in q["literal.tags_ss"]
    assert calls[0]["body"].startswith(b"%PDF")

    run(wb_folder, "worldbank", "s", sender)  # nothing new
    assert len(calls) == 2


def test_changed_file_is_resent(wb_folder, fake_server):
    url, calls, _ = fake_server
    sender = make_sender({"type": "solr", "url": url})
    run(wb_folder, "worldbank", "s", sender)
    meta = [json.loads(line) for line in (wb_folder / "meta.jsonl").read_text().splitlines()]
    meta[0]["sha256"] = "0" * 64
    (wb_folder / "meta.jsonl").write_text("".join(json.dumps(m) + "\n" for m in meta))
    run(wb_folder, "worldbank", "s", sender)
    assert len(calls) == 3


def test_corpusminder_sender_posts_one_bundle(wb_folder, fake_server, monkeypatch):
    url, calls, state = fake_server
    state["reply"] = {"corpusId": 59, "jobId": 7}
    monkeypatch.setenv("CM_KEY", "secret-key")
    sender = make_sender({"type": "corpusminder", "url": url, "corpus": "policy-docs", "api_key_env": "CM_KEY"})
    run(wb_folder, "worldbank", "cm", sender)

    assert len(calls) == 1
    c = calls[0]
    assert c["path"] == "/api/corpus"
    assert c["headers"]["Authorization"] == "Bearer secret-key"
    msg = email.message_from_bytes(
        b"Content-Type: " + c["headers"]["Content-Type"].encode() + b"\r\n\r\n" + c["body"])
    parts = {p.get_param("name", header="content-disposition"): p for p in msg.get_payload()}
    assert parts["name"].get_payload(decode=True) == b"policy-docs"
    z = zipfile.ZipFile(io.BytesIO(parts["files"].get_payload(decode=True)))
    manifest = [json.loads(line) for line in z.read("manifest.jsonl").decode().splitlines()]
    assert [m["id"] for m in manifest] == ["worldbank:1", "worldbank:2"]
    assert sorted(z.namelist()) == ["manifest.jsonl", "wb-1-doc.pdf", "wb-2-doc.pdf"]
    ledger = [json.loads(line) for line in (wb_folder / "sent-cm.jsonl").read_text().splitlines()]
    assert {r["job_id"] for r in ledger} == {7}


def test_failed_batch_raises_and_records_nothing(wb_folder, fake_server, monkeypatch):
    url, _calls, state = fake_server
    state["status"] = 500
    monkeypatch.setenv("CM_KEY", "k")
    sender = make_sender({"type": "corpusminder", "url": url, "corpus": "x", "api_key_env": "CM_KEY"})
    with pytest.raises(HttpError):
        run(wb_folder, "worldbank", "cm", sender)
    assert not (wb_folder / "sent-cm.jsonl").exists()


def test_missing_api_key_env_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("NOPE", raising=False)
    with pytest.raises(SystemExit, match="NOPE"):
        make_sender({"type": "corpusminder", "url": "http://x", "corpus": "c", "api_key_env": "NOPE"})


def test_missing_file_is_skipped_and_named_on_stderr(wb_folder, capsys):
    full = load_items(wb_folder, "worldbank")
    capsys.readouterr()
    victim = full[0].file
    victim.unlink()
    items = load_items(wb_folder, "worldbank")
    err = capsys.readouterr().err
    assert len(items) == len(full) - 1
    assert f"missing file for {full[0].id}: {victim}" in err
    assert "skipped 1 meta record(s)" in err


def test_unset_solr_auth_env_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("UNSET_VAR", raising=False)
    with pytest.raises(SystemExit, match="UNSET_VAR"):
        make_sender({"type": "solr", "url": "http://x", "auth_env": "UNSET_VAR"})
