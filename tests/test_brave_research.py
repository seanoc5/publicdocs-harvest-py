import json
import subprocess
import sys
import urllib.parse

import pytest

from publicdocs_harvest.http import HttpError
from publicdocs_harvest.items import load_items
from publicdocs_harvest.research import main as research_main
from publicdocs_harvest.research import run_research
from publicdocs_harvest.robots import Robots


def run_cli(module, *args, env=None):
    return subprocess.run([sys.executable, "-m", module, *args], capture_output=True, text=True, env=env, check=False)


@pytest.fixture
def brave_site(fake_server):
    url, calls, state = fake_server
    results = [
        {"url": f"{url}/report.pdf", "title": "A Report", "description": "d1"},
        {"url": f"{url}/page.html", "title": "A Page", "description": "d2"},
        {"url": f"{url}/picture.png", "title": "A Picture"},
        {"url": f"{url}/private/x.html", "title": "Blocked"},
    ]
    state["get"].update({
        "/web/search": (200, "application/json", json.dumps({"web": {"results": results}}).encode()),
        "/report.pdf": (200, "application/pdf", b"%PDF-1.4 report"),
        "/page.html": (200, "text/html; charset=utf-8", b"<html><title>A Page</title></html>"),
        "/picture.png": (200, "image/png", b"\x89PNG"),
        "/private/x.html": (200, "text/html", b"<html>secret</html>"),
        "/robots.txt": (200, "text/plain", b"User-agent: *\nDisallow: /private/\n"),
    })
    return url, calls


def test_brave_fetch_saves_documents_and_skips_the_rest(brave_site, tmp_path):
    url, calls = brave_site
    env = {"BRAVE_API_KEY": "bk", "PATH": "", "PYTHONPATH": ""}
    r = run_cli("publicdocs_harvest.sources.brave", "fetch", "--out", str(tmp_path), "--query", "natural capital",
                "--goggle", "$boost=3,site=worldbank.org", "--delay", "0", "--api", url, env=env)
    assert r.returncode == 0, r.stderr
    search = next(c for c in calls if c["path"].startswith("/web/search"))
    q = urllib.parse.parse_qs(urllib.parse.urlparse(search["path"]).query)
    assert q["q"] == ["natural capital"] and q["goggles"] == ["$boost=3,site=worldbank.org"]
    assert search["headers"]["X-Subscription-Token"] == "bk"
    meta = [json.loads(line) for line in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert [m["title"] for m in meta] == ["A Report", "A Page"]  # png: wrong type; /private/: robots.txt
    assert "robots.txt" in r.stderr and "image/png" in r.stderr

    items = load_items(tmp_path, "brave")
    assert all(i.id.startswith("brave:") for i in items)
    assert "query:natural capital" in items[0].tags

    r2 = run_cli("publicdocs_harvest.sources.brave", "fetch", "--out", str(tmp_path), "--query", "natural capital",
                 "--delay", "0", "--api", url, env=env)
    assert "done: 0 new documents" in r2.stdout


@pytest.mark.parametrize("content_type, body", [
    ("text/html", b'<script src="/_Incapsula_Resource?test"></script>'),
    ("text/html", b"  \n<HTML><body>Access denied</body></HTML>"),
    ("text/html; charset=utf-8", b"\xef\xbb\xbf<!DOCTYPE html>"),
    ("text/plain", b"<head><title>Please wait</title></head>"),
    ("text/html", b"Blocked: <script>check()</script>"),
])
def test_robots_html_challenge_blocks_host(fake_server, content_type, body):
    url, calls, state = fake_server
    state["get"]["/robots.txt"] = (200, content_type, body)
    robots = Robots()
    assert not robots.allowed(f"{url}/a.pdf")
    assert not robots.allowed(f"{url}/b.pdf")
    assert [c["path"] for c in calls] == ["/robots.txt"]


@pytest.mark.parametrize("content_type", ["text/html", "text/plain"])
def test_robots_parses_rules_regardless_of_content_type(fake_server, content_type):
    url, _, state = fake_server
    body = b"# Ignore <script> in comments\nUser-agent: *\nDisallow: /private/\nDisallow: /<archive>/\n"
    state["get"]["/robots.txt"] = (200, content_type, body)
    robots = Robots()
    assert robots.allowed(f"{url}/public/a.pdf")
    assert not robots.allowed(f"{url}/private/b.pdf")
    assert not robots.allowed(f"{url}/%3Carchive%3E/c.pdf")


def test_robots_403_blocks_404_allows(fake_server):
    url, calls, state = fake_server
    r = Robots()
    assert r.allowed(f"{url}/a.pdf")  # robots.txt 404 -> allowed
    state["get"]["/robots.txt"] = (403, "text/plain", b"")
    r = Robots()
    assert not r.allowed(f"{url}/a.pdf")
    ua = next(c for c in calls if c["path"] == "/robots.txt")["headers"]["User-Agent"]
    assert ua.startswith("publicdocs-harvest/")


def test_research_posts_queries_to_forum_topic(fake_server):
    url, calls, state = fake_server
    state["reply"] = {"ran": 2}
    out = run_research(url, "key", 12, 345, ["a", "b"], 5)
    assert out == {"ran": 2}
    c = calls[0]
    assert c["path"] == "/api/forums/12/research-packs/345/searches"
    assert json.loads(c["body"]) == {"queries": ["a", "b"], "count": 5}
    assert c["headers"]["Authorization"] == "Bearer key"


def test_research_optional_fields_and_omits_unset_keys(fake_server):
    url, calls, state = fake_server
    state["reply"] = {"ran": 1}

    run_research(url, "key", 1, 2, ["only-query"])
    assert json.loads(calls[-1]["body"]) == {"queries": ["only-query"]}

    run_research(
        url,
        "key",
        1,
        2,
        ["q"],
        count=10,
        pages=3,
        goggle="$boost=2,site=un.org",
        reading_list_id=7,
        target_corpus_id=9,
    )
    assert json.loads(calls[-1]["body"]) == {
        "queries": ["q"],
        "count": 10,
        "pages": 3,
        "goggle": "$boost=2,site=un.org",
        "readingListId": 7,
        "targetCorpusId": 9,
    }


def _write_research_cfg(tmp_path, url: str):
    cfg = tmp_path / "targets.toml"
    cfg.write_text(
        f'[targets.cm]\ntype = "corpusminder"\nurl = "{url}"\napi_key_env = "CM_TEST_KEY"\n',
        encoding="utf-8",
    )
    return cfg


def test_research_cli_goggle_file_pages_and_target_corpus(fake_server, tmp_path, monkeypatch):
    url, calls, state = fake_server
    state["reply"] = {"ran": 1}
    cfg = _write_research_cfg(tmp_path, url)
    goggle_text = "! Policy Goggle — café\n$boost=3,site=worldbank.org\n"
    goggle_file = tmp_path / "rules.goggle"
    goggle_file.write_text(goggle_text, encoding="utf-8")

    env = {"CM_TEST_KEY": "secret-key", "PATH": "", "PYTHONPATH": ""}
    r = run_cli(
        "publicdocs_harvest.research",
        "--config", str(cfg),
        "--target", "cm",
        "--forum", "12",
        "--topic", "345",
        "--query", "natural capital",
        "--pages", "5",
        "--goggle-file", str(goggle_file),
        "--target-corpus-id", "42",
        env=env,
    )
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"ran": 1}
    assert json.loads(calls[0]["body"]) == {
        "queries": ["natural capital"],
        "pages": 5,
        "goggle": goggle_text,
        "targetCorpusId": 42,
    }

    monkeypatch.setenv("CM_TEST_KEY", "secret-key")
    rc = research_main([
        "--config", str(cfg),
        "--target", "cm",
        "--forum", "12",
        "--topic", "345",
        "--query", "fiscal policy",
        "--pages", "1",
        "--reading-list-id", "11",
    ])
    assert rc == 0
    assert json.loads(calls[1]["body"]) == {
        "queries": ["fiscal policy"],
        "pages": 1,
        "readingListId": 11,
    }


@pytest.mark.parametrize(
    "conflict_args",
    [
        ["--goggle", "$boost=1,site=un.org", "--goggle-file", "rules.goggle"],
        ["--goggle", "$boost=1,site=un.org", "--reading-list-id", "7"],
        ["--goggle-file", "rules.goggle", "--reading-list-id", "7"],
        ["--goggle", "$boost=1,site=un.org", "--goggle-file", "rules.goggle", "--reading-list-id", "7"],
    ],
)
def test_research_cli_rejects_mutually_exclusive_scope_flags(fake_server, tmp_path, capsys, conflict_args):
    url, calls, _state = fake_server
    cfg = _write_research_cfg(tmp_path, url)
    goggle_file = tmp_path / "rules.goggle"
    goggle_file.write_text("$boost=1\n", encoding="utf-8")
    resolved = [str(goggle_file) if a == "rules.goggle" else a for a in conflict_args]

    with pytest.raises(SystemExit) as exc:
        research_main([
            "--config", str(cfg),
            "--target", "cm",
            "--forum", "1",
            "--topic", "2",
            "--query", "q",
            *resolved,
        ])
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "not allowed with argument" in err
    assert calls == []


@pytest.mark.parametrize("bad_args", [["--pages", "0"], ["--pages", "6"], ["--pages", "-1"], ["--count", "0"], ["--count", "21"]])
def test_research_cli_validates_pages_and_count_bounds(fake_server, tmp_path, capsys, bad_args):
    url, calls, _state = fake_server
    cfg = _write_research_cfg(tmp_path, url)

    with pytest.raises(SystemExit) as exc:
        research_main([
            "--config", str(cfg),
            "--target", "cm",
            "--forum", "1",
            "--topic", "2",
            "--query", "q",
            *bad_args,
        ])
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "must be between" in err
    assert calls == []


def test_research_disabled_surfaces_status(fake_server):
    url, _calls, state = fake_server
    state["status"] = 503
    with pytest.raises(HttpError) as e:
        run_research(url, "key", 1, 2, ["a"], None)
    assert e.value.status == 503


def test_brave_manifest_entry_id_tag():
    from publicdocs_harvest.sources.brave import manifest_entry

    rec = {"id": "abc123", "url": "https://example.org/x", "query": "q", "sha256": "ab" * 32}
    tags = manifest_entry(rec, "files/x.html")["tags"]
    assert "id:brave:abc123" in tags
    assert not [t for t in tags if t.startswith("iso3:")]
