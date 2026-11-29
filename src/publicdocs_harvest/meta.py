"""Reading a source folder's ``meta.jsonl`` (no imports from the source registry, so sources can use it)."""

from __future__ import annotations

import json
from pathlib import Path


def read_meta(meta_path: Path) -> list[dict]:
    """Last record wins per publisher id, so a re-fetched document replaces its older line."""
    seen: dict[str, dict] = {}
    if meta_path.exists():
        for line in meta_path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                seen[str(rec["id"])] = rec
    return list(seen.values())
