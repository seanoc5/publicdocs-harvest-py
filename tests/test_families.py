import csv
import json
from pathlib import Path

import pytest

from publicdocs_harvest import families
from publicdocs_harvest.sources import imf, undp_nhdr, worldbank
from publicdocs_harvest.sources.imf import manifest_entry as imf_entry
from publicdocs_harvest.sources.undp_nhdr import manifest_entry as nhdr_entry
from publicdocs_harvest.sources.worldbank import manifest_entry as wb_entry

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def cw():
    return families.load(families.REPO_COPY)


def test_parse_skips_comments_normalises_and_defaults_to_unmapped():
    c = families.parse("# draft\nsource,publisher_doc_type,family,notes\n"
                       "worldbank,Poverty  Assessment,poverty-social,\n\nimf,Article IV,macro,\"a, b\"\n")
    assert c.family("worldbank", "poverty assessment") == "poverty-social"
    assert c.family("WorldBank", " Poverty Assessment ") == "poverty-social"
    assert c.family("imf", "Article IV") == "macro"
    assert c.family("imf", "Something else") == families.UNMAPPED
    assert c.family("worldbank", None) == families.UNMAPPED
    assert c.families == ["poverty-social", "macro"]


def test_blank_family_is_unmapped():
    c = families.parse("source,publisher_doc_type,family,notes\nimf,Country Report,,\n")
    assert c.family("imf", "Country Report") == families.UNMAPPED


def test_crosswalk_has_one_row_per_type_and_a_draft_marker():
    text = families.REPO_COPY.read_text()
    assert "DRAFT" in text.splitlines()[0]
    body = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    keys = [(r["source"], r["publisher_doc_type"].casefold()) for r in csv.DictReader(body)]
    assert len(keys) == len(set(keys))


def test_every_world_bank_type_we_harvest_is_mapped(cw):
    for t in set(worldbank.DEFAULT_DOC_TYPES) | {t for p in worldbank.PRESETS.values() for t in p}:
        assert cw.family("worldbank", t) != families.UNMAPPED, t


def test_every_wds_docty_facet_value_is_listed(cw):
    facet = json.loads((FIX / "wds_docty_facet.json").read_text())["documents"]["facets"]["docty_exact"]
    assert len(facet) == 100
    missing = [v["name"] for v in facet.values() if (("worldbank", " ".join(v["name"].split()).casefold())
                                                      not in cw.map)]
    assert missing == []


def test_imf_and_nhdr_types_are_mapped(cw):
    for title in ("Brazil: Selected Issues", "India: 2021 Article IV Consultation", "Bolivia"):
        assert cw.family("imf", imf.doc_type(title)) != families.UNMAPPED
    assert cw.family("undp_nhdr", undp_nhdr.DOCTY) == "poverty-social"
    assert cw.family("imf", "Article IV") == "macro-economic-assessment"
    assert cw.family("worldbank", "Country Partnership Framework") == "country-strategy"


def test_suggested_families_present(cw):
    for f in ("country-strategy", "macro-economic-assessment", "poverty-social", "climate-development",
              "sector-policy-note", "selected-issues-technical-annex"):
        assert f in cw.families


def test_manifest_entries_carry_family_tags():
    wb = wb_entry({"id": "1", "sha256": "x", "docty": "Poverty Assessment"}, "f.pdf")
    assert "family:poverty-social" in wb["tags"]
    assert "family:unmapped" in wb_entry({"id": "1", "sha256": "x", "docty": "Novel Type"}, "f.pdf")["tags"]
    assert "family:unmapped" in wb_entry({"id": "1", "sha256": "x"}, "f.pdf")["tags"]
    im = imf_entry({"id": "10.5089/1", "sha256": "x", "docty": "Article IV", "country": "Bolivia"}, "f.pdf")
    assert "family:macro-economic-assessment" in im["tags"]
    nh = nhdr_entry({"id": "s", "sha256": "x", "country": "KEN"}, "f.pdf")
    assert "family:poverty-social" in nh["tags"]


def test_env_override_points_at_an_edited_copy(tmp_path, monkeypatch):
    edited = tmp_path / "mine.csv"
    edited.write_text("source,publisher_doc_type,family,notes\nworldbank,Poverty Assessment,my-family,\n")
    monkeypatch.setenv("PUBLICDOCS_FAMILIES", str(edited))
    monkeypatch.setattr(families, "_default", None)
    try:
        assert families.family_tag("worldbank", "Poverty Assessment") == "family:my-family"
    finally:
        monkeypatch.setattr(families, "_default", None)
