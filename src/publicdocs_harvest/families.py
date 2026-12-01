"""Document families: the crosswalk from a publisher's document-type names to cross-source families.

The crosswalk is a plain CSV (``docs/doc-families.csv``: ``source, publisher_doc_type, family, notes``) that
domain experts edit; nothing about it is hard-coded. A document type that is not listed is family ``unmapped``
(never dropped). Set ``PUBLICDOCS_FAMILIES`` to point manifest building at an edited copy.
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path

UNMAPPED = "unmapped"
PACKAGED = Path(__file__).with_name("doc-families.csv")  # shipped in the wheel (see pyproject.toml)
REPO_COPY = Path(__file__).resolve().parents[2] / "docs" / "doc-families.csv"  # source checkout


def _key(source: str, doc_type: str | None) -> tuple[str, str]:
    return source.strip().casefold(), " ".join((doc_type or "").split()).casefold()


class Crosswalk:
    def __init__(self, rows: list[dict]):
        self.map: dict[tuple[str, str], str] = {}
        self.families: list[str] = []  # in order of first appearance
        for r in rows:
            fam = (r.get("family") or "").strip() or UNMAPPED
            self.map[_key(r["source"], r.get("publisher_doc_type"))] = fam
            if fam not in self.families:
                self.families.append(fam)

    def family(self, source: str, doc_type: str | None) -> str:
        return self.map.get(_key(source, doc_type), UNMAPPED)


def parse(text: str) -> Crosswalk:
    body = "".join(line for line in text.splitlines(True) if line.strip() and not line.lstrip().startswith("#"))
    return Crosswalk(list(csv.DictReader(io.StringIO(body))))


def load(path: Path | str | None = None) -> Crosswalk:
    return parse(Path(path).read_text(encoding="utf-8"))


_default: Crosswalk | None = None


def default_path() -> Path:
    env = os.environ.get("PUBLICDOCS_FAMILIES")
    if env:
        return Path(env)
    return PACKAGED if PACKAGED.exists() else REPO_COPY


def default() -> Crosswalk:
    """The crosswalk used for manifest ``family:`` tags (loaded once per process)."""
    global _default
    if _default is None:
        _default = load(default_path())
    return _default


def family_tag(source: str, doc_type: str | None) -> str:
    return f"family:{default().family(source, doc_type)}"


def publisher_type_tags(doc_type: str | None) -> list[str]:
    """Tag for a document type the publisher itself supplies, verbatim (never for a type we inferred)."""
    return [f"publisher-type:{doc_type}"] if doc_type else []


def harvester_type_tags(doc_type: str | None, method: str) -> list[str]:
    """Tags for a document type the harvester inferred: the value plus the id of the method that produced it."""
    return [f"harvester-type:{doc_type}", f"type-method:{method}"] if doc_type else []
