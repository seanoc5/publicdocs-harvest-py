import tomllib
from pathlib import Path

import pytest

from publicdocs_harvest import load
from publicdocs_harvest.sources import SOURCES

ROOT = Path(__file__).resolve().parent.parent


def test_every_source_harvester_script_is_registered_or_excluded():
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    seen = 0
    for script, target in scripts.items():
        module, _, _ = target.partition(":")
        if not module.startswith("publicdocs_harvest.sources."):
            continue
        seen += 1
        name = module.rsplit(".", 1)[1]
        assert name in SOURCES, f"{script}: {name} is missing from sources/__init__.py SOURCES"
        mod = SOURCES[name]
        has_load, skip = getattr(mod, "LOAD", None), getattr(mod, "LOAD_SKIP", None)
        assert bool(has_load) != bool(skip), f"{script}: declare exactly one of LOAD (run by publicdocs-load) or LOAD_SKIP (reason)"
        if has_load:
            assert set(has_load["args"]) <= set(load.OPTIONS)
    assert seen >= 7
    assert set(load.registry()) == {n for n, m in SOURCES.items() if getattr(m, "LOAD", None)}
    assert {"brave", "govinfo"}.isdisjoint(load.registry())


class StubSender:
    pass


@pytest.fixture
def calls(monkeypatch, tmp_path):
    log = []

    def fake_fetch(name, argv):
        log.append(("fetch", name, argv))
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "meta.jsonl").write_text("")
        return 0

    monkeypatch.setattr(load, "run_fetch", fake_fetch)
    monkeypatch.setattr(load, "run_send", lambda out, name, target, sender: log.append(("send", name, target)) or 0)
    return log


OPTS = {"countries": "KEN,BOL", "since": "2021-01-01", "until": None, "limit": 1, "delay": None}


def test_each_source_is_sent_right_after_its_fetch(calls, tmp_path):
    fails = load.load_all(["worldbank", "imf", "oecd_surveys"], tmp_path, OPTS, "X", StubSender())
    assert fails == 0
    assert [(k, n) for k, n, *_ in calls] == [("fetch", "worldbank"), ("send", "worldbank"), ("fetch", "imf"),
                                              ("send", "imf"), ("fetch", "oecd_surveys"), ("send", "oecd_surveys")]
    argv = calls[0][2]
    assert argv[:3] == ["fetch", "--out", str(tmp_path / "worldbank")]
    assert argv[3:] == ["--countries", "KEN,BOL", "--since", "2021-01-01", "--limit", "1", "--preset", "country-reports"]


def test_no_send_only_fetches(calls, tmp_path):
    load.load_all(["undp_nhdr"], tmp_path, OPTS, None, None)
    assert [c[0] for c in calls] == ["fetch"]


def test_failures_are_counted_and_do_not_stop_later_sources(calls, tmp_path, monkeypatch):
    def boom(out, name, target, sender):
        calls.append(("send", name, target))
        if name == "worldbank":
            raise RuntimeError("target down")

    monkeypatch.setattr(load, "run_send", boom)
    fails = load.load_all(["worldbank", "un_country_teams"], tmp_path, OPTS, "X", StubSender())
    assert fails == 1
    assert [(k, n) for k, n, *_ in calls] == [("fetch", "worldbank"), ("send", "worldbank"),
                                              ("fetch", "un_country_teams"), ("send", "un_country_teams")]


def test_fetch_crash_still_sends_what_exists_and_counts_failure(calls, tmp_path, monkeypatch):
    def crash(name, argv):
        Path(argv[2]).mkdir(parents=True)
        (Path(argv[2]) / "meta.jsonl").write_text("")
        raise SystemExit("host banned")

    monkeypatch.setattr(load, "run_fetch", crash)
    assert load.load_all(["un_country_teams"], tmp_path, OPTS, "X", StubSender()) == 1
    assert calls == [("send", "un_country_teams", "X")]


def test_imf_needs_countries(calls, tmp_path):
    load.load_all(["imf"], tmp_path, {**OPTS, "countries": None}, "X", StubSender())
    assert calls == []


def test_dry_run_lists_fetch_and_send_without_running(tmp_path, capsys, calls):
    cfg = tmp_path / "targets.toml"
    cfg.write_text('[targets.X]\ntype = "solr"\nurl = "http://localhost:8983/solr/x"\n')
    rc = load.main(["--countries", "KEN,BOL", "--since", "2021-01-01", "--limit", "1", "--config", str(cfg),
                    "--target", "X", "--dry-run", "--out", str(tmp_path / "d")])
    out = capsys.readouterr().out
    assert rc == 0 and calls == []
    for name in load.registry():
        assert f"== {name}: fetch --out" in out
        assert f"== {name}: then send" in out


def test_cli_requires_target_unless_no_send(tmp_path):
    with pytest.raises(SystemExit):
        load.main(["--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        load.main(["--sources", "brave", "--no-send"])
