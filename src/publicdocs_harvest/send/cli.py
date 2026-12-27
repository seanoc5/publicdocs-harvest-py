"""publicdocs-send: deliver a source folder's harvested items to one configured target.

  publicdocs-send --out ./data/worldbank --source worldbank --config targets.toml --target local-solr

targets.toml (keep it out of version control if it names private hosts):

  [targets.local-solr]
  type = "solr"
  url = "http://localhost:8983/solr/publicdocs"

  [targets.my-corpusminder]
  type = "corpusminder"
  url = "https://corpusminder.example.org"
  corpus = "policy-docs"
  api_key_env = "CORPUSMINDER_API_KEY"
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

from ..bundle import plan_parts, split_oversized
from ..items import load_items
from .base import Ledger, Sender
from .corpusminder import CorpusminderSender
from .solr import SolrSender

SENDERS: dict[str, type[Sender]] = {"solr": SolrSender, "corpusminder": CorpusminderSender}


def make_sender(cfg: dict) -> Sender:
    cfg = dict(cfg)
    kind = cfg.pop("type", None)
    if kind not in SENDERS:
        raise SystemExit(f"target type must be one of {sorted(SENDERS)}, got {kind!r}")
    return SENDERS[kind](**cfg)


def run(out: Path, source: str, target: str, sender: Sender, limit: int | None = None, dry_run: bool = False) -> int:
    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")
    ledger = Ledger(out / f"sent-{target}.jsonl")
    pending = [i for i in load_items(out, source) if not ledger.is_current(i)]
    if limit is not None:
        pending = pending[:limit]
    pending, oversized = split_oversized(pending, sender.limits.max_entry_bytes)
    for i in oversized:
        print(f"skip (over entry cap): {i.id} {i.size // (1024 * 1024)}MB", file=sys.stderr)
    parts = plan_parts(pending, sender.limits.max_bytes, sender.limits.max_items)
    print(f"{target}: {len(pending)} items to send in {len(parts)} batch(es)")
    if dry_run:
        return 0
    sent = 0
    for n, part in enumerate(parts, 1):
        receipts = sender.send_batch(part)  # raises on failure; the ledger keeps everything sent so far
        ledger.record(part, receipts)
        sent += len(part)
        print(f"batch {n}/{len(parts)}: {len(part)} items, {sent} sent")
    if sent > 0:
        sender.finish()
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", required=True, help="source folder (holds meta.jsonl and files/)")
    p.add_argument("--source", required=True, help="source name, e.g. worldbank")
    p.add_argument("--config", required=True, help="targets TOML file")
    p.add_argument("--target", required=True, help="target name in the config")
    p.add_argument("--limit", type=int, help="send at most this many items this run (must be positive)")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    if a.limit is not None and a.limit <= 0:
        p.error("--limit must be positive")
    cfg = tomllib.loads(Path(a.config).read_text()).get("targets", {})
    if a.target not in cfg:
        raise SystemExit(f"no target {a.target!r} in {a.config}; have: {', '.join(cfg) or 'none'}")
    return run(Path(a.out), a.source, a.target, make_sender(cfg[a.target]), a.limit, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
