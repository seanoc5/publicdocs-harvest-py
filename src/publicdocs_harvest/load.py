"""publicdocs-load: harvest every registered source, sending each source's folder to the target right after its fetch.

  publicdocs-load --countries KEN,BOL --since 2021-01-01 --limit 1 --config targets.toml --target my-target

Each source module declares ``LOAD`` (which loader options its fetch takes) or ``LOAD_SKIP`` (why it is not
country-driven); a test fails when a ``publicdocs-<source>`` script has neither. Sending reuses ``publicdocs-send``
(per-target ledger, dedup, batch limits), so a folder with nothing new sends nothing. Output goes to
``<out>/<source>/``. Exit code is 1 if any fetch or send failed; a failure never stops the later sources.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
import traceback
from pathlib import Path

from .send.base import Sender
from .send.cli import make_sender
from .send.cli import run as send_run
from .sources import SOURCES

OPTIONS = ("countries", "since", "until", "limit", "delay")


def registry() -> dict[str, dict]:
    """Source name -> its LOAD declaration, in SOURCES order (sources with only LOAD_SKIP are left out)."""
    return {name: mod.LOAD for name, mod in SOURCES.items() if getattr(mod, "LOAD", None)}


def fetch_argv(load: dict, out: Path, opts: dict) -> list[str]:
    argv = ["fetch", "--out", str(out)]
    for name in load["args"]:
        if opts.get(name) is not None:
            argv += [f"--{name}", str(opts[name])]
    return argv + list(load.get("extra", []))


def run_fetch(name: str, argv: list[str]) -> int:
    return SOURCES[name].main(argv)


def run_send(out: Path, name: str, target: str, sender: Sender) -> int:
    return send_run(out, name, target, sender)


def load_all(names: list[str], base: Path, opts: dict, target: str | None, sender: Sender | None,
             dry_run: bool = False) -> int:
    """Fetch then send each named source in turn (``target`` None = harvest only); returns the number of failed steps."""
    reg = registry()
    failures = 0
    for name in names:
        load = reg[name]
        out = base / name
        if load.get("needs_countries") and not opts.get("countries"):
            print(f"== {name}: skipped (needs --countries)")
            continue
        argv = fetch_argv(load, out, opts)
        print(f"== {name}: {' '.join(argv)}")
        if target is None:
            print(f"== {name}: send disabled")
        else:
            print(f"== {name}: then send {out} to target {target}")
        if dry_run:
            continue
        try:
            if run_fetch(name, argv):
                print(f"{name}: fetch exited non-zero", file=sys.stderr)
                failures += 1
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a source failing must not stop the others; send what it did produce
            print(f"{name}: fetch failed: {e!r}", file=sys.stderr)
            failures += 1
        if target is None or not (out / "meta.jsonl").exists():
            continue
        try:
            run_send(out, name, target, sender)
        except (Exception, SystemExit) as e:  # noqa: BLE001
            traceback.print_exc()
            print(f"{name}: send failed: {e!r}", file=sys.stderr)
            failures += 1
    return failures


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="data", help="base folder; each source writes to <out>/<source> (default: data)")
    p.add_argument("--sources", help=f"comma-separated subset of: {', '.join(registry())} (default: all)")
    p.add_argument("--countries", help="comma-separated ISO3 codes, passed to every source that takes them")
    p.add_argument("--since", help="earliest document date, YYYY-MM-DD")
    p.add_argument("--until", help="latest document date, YYYY-MM-DD")
    p.add_argument("--limit", type=int, help="new documents per country, per source (each source's default if unset)")
    p.add_argument("--delay", type=float, help="seconds between requests (each source keeps its own minimum)")
    p.add_argument("--config", help="targets TOML file (see publicdocs-send)")
    p.add_argument("--target", help="target name in the config")
    p.add_argument("--no-send", action="store_true", help="harvest only")
    p.add_argument("--dry-run", action="store_true", help="print what would be fetched and sent, do nothing")
    a = p.parse_args(argv)

    reg = registry()
    names = [s.strip() for s in a.sources.split(",") if s.strip()] if a.sources else list(reg)
    bad = [n for n in names if n not in reg]
    if bad:
        p.error(f"not loadable: {', '.join(bad)}; loadable: {', '.join(reg)}")

    sender = None
    if not a.no_send:
        if not (a.config and a.target):
            p.error("--config and --target are required unless --no-send")
        cfg = tomllib.loads(Path(a.config).read_text()).get("targets", {})
        if a.target not in cfg:
            p.error(f"no target {a.target!r} in {a.config}; have: {', '.join(cfg) or 'none'}")
        if not a.dry_run:
            sender = make_sender(cfg[a.target])
    opts = {k: getattr(a, k) for k in OPTIONS}
    failures = load_all(names, Path(a.out), opts, None if a.no_send else a.target, sender, a.dry_run)
    print(f"done: {len(names)} source(s), {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
