"""Harvested items, read back from a source folder's ``meta.jsonl``."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from .meta import read_meta
from .sources import get_source


@dataclass(frozen=True)
class Item:
    """One harvested file. ``id`` is stable across runs and hosts: ``<source>:<publisher id>``."""

    id: str
    file: Path
    size: int
    sha256: str
    entry: dict  # manifest entry (see docs/manifest.md); entry["path"] is the file's name inside a bundle

    @property
    def title(self) -> str:
        return self.entry.get("title") or ""

    @property
    def tags(self) -> list[str]:
        return list(self.entry.get("tags") or [])


def load_items(out: Path, source: str) -> list[Item]:
    mod = get_source(source)
    items = []
    missing = 0
    for rec in read_meta(out / "meta.jsonl"):
        f = out / rec["path"]
        if not f.exists():
            print(f"missing file for {source}:{rec['id']}: {f}", file=sys.stderr)
            missing += 1
            continue
        item_id = f"{source}:{rec['id']}"
        entry = mod.manifest_entry(rec, f.name)
        entry["id"] = item_id
        items.append(Item(id=item_id, file=f, size=f.stat().st_size, sha256=rec["sha256"], entry=entry))
    if missing:
        print(f"skipped {missing} meta record(s) with missing files", file=sys.stderr)
    return items
