from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from ..items import Item


@dataclass
class BatchLimits:
    max_items: int | None = None
    max_bytes: int = 90 * 1024 * 1024
    max_entry_bytes: int | None = None  # items above this are skipped, with a warning


class Sender(ABC):
    """Sends a batch; returns one receipt per item (a remote id, job id, ... recorded in the ledger)."""

    limits = BatchLimits()

    @abstractmethod
    def send_batch(self, items: list[Item]) -> list[dict]: ...

    def finish(self) -> None:
        """Called once after the last batch (e.g. a commit)."""


class Ledger:
    """Append-only record of what one target has accepted: one JSON line per item."""

    def __init__(self, path: Path):
        self.path = path
        self.sent: dict[str, str] = {}
        if path.exists():
            for line in path.read_text().splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.sent[rec["id"]] = rec["sha256"]

    def is_current(self, item: Item) -> bool:
        return self.sent.get(item.id) == item.sha256

    def record(self, items: list[Item], receipts: list[dict]) -> None:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.path.open("a") as f:
            for it, r in zip(items, receipts):
                f.write(json.dumps({"id": it.id, "sha256": it.sha256, "at": now, **r}) + "\n")
                self.sent[it.id] = it.sha256
