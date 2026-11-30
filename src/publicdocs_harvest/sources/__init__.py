"""Source registry: each source module writes ``files/`` + ``meta.jsonl`` and maps a meta record to a manifest entry."""

from types import ModuleType

from . import brave, govinfo, imf, worldbank

SOURCES: dict[str, ModuleType] = {"worldbank": worldbank, "brave": brave, "govinfo": govinfo, "imf": imf}


def get_source(name: str) -> ModuleType:
    try:
        return SOURCES[name]
    except KeyError:
        raise SystemExit(f"unknown source {name!r}; known: {', '.join(sorted(SOURCES))}") from None
