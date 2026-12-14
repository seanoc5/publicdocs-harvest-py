"""Source registry: each source module writes ``files/`` + ``meta.jsonl`` and maps a meta record to a manifest entry."""

from types import ModuleType

from . import adb, brave, govinfo, imf, oecd_surveys, un_country_teams, undp_nhdr, worldbank

SOURCES: dict[str, ModuleType] = {
    "worldbank": worldbank, "brave": brave, "govinfo": govinfo, "imf": imf, "undp_nhdr": undp_nhdr,
    "oecd_surveys": oecd_surveys, "un_country_teams": un_country_teams, "adb": adb,
}


def get_source(name: str) -> ModuleType:
    try:
        return SOURCES[name]
    except KeyError:
        raise SystemExit(f"unknown source {name!r}; known: {', '.join(sorted(SOURCES))}") from None
