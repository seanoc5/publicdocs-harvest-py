import json
import subprocess
import sys
import urllib.parse

import pytest

from publicdocs_harvest.http import HttpError
from publicdocs_harvest.items import load_items
from publicdocs_harvest.research import run_research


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


def test_robots_403_blocks_404_allows(fake_server):
    from publicdocs_harvest.sources.brave import Robots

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
