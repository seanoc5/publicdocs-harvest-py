"""Zip bundles: harvested files plus ``manifest.jsonl`` at the zip root (docs/manifest.md)."""

from __future__ import annotations

import json
import zipfile
from typing import BinaryIO

from .items import Item


def split_oversized(items: list[Item], max_entry_bytes: int | None) -> tuple[list[Item], list[Item]]:
    if not max_entry_bytes:
        return items, []
    return [i for i in items if i.size <= max_entry_bytes], [i for i in items if i.size > max_entry_bytes]


def plan_parts(items: list[Item], max_bytes: int, max_items: int | None = None) -> list[list[Item]]:
    """Greedy split in input order; a single item larger than ``max_bytes`` still gets a part of its own."""
    parts: list[list[Item]] = []
    size = 0
    for it in items:
        if not parts or (parts[-1] and (size + it.size > max_bytes or (max_items and len(parts[-1]) >= max_items))):
            parts.append([])
            size = 0
        parts[-1].append(it)
        size += it.size
    return parts


def write_zip(items: list[Item], fp: BinaryIO) -> None:
    with zipfile.ZipFile(fp, "w", zipfile.ZIP_STORED) as z:
        for it in items:
            z.write(it.file, it.entry["path"])
        z.writestr("manifest.jsonl", "".join(json.dumps(it.entry) + "\n" for it in items))
