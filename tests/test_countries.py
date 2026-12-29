from publicdocs_harvest.countries import countries_in_text, iso3_codes, iso3_tags, name_for_iso3


def test_name_for_iso3_ignores_case_and_outer_whitespace():
    assert name_for_iso3("  kEn ") == "Kenya"
    assert name_for_iso3("ZZZ") is None


def test_country_lists_keep_compound_names_and_first_occurrence_order():
    assert iso3_codes("Kenya") == ["KEN"]
    assert iso3_tags("Kenya") == ["iso3:KEN"]
    value = "Kenya; Korea, Republic of, East Asia; Guatemala, South Korea; kenya"
    assert iso3_codes(value) == ["KEN", "KOR", "GTM"]
    assert iso3_tags(value) == ["iso3:KEN", "iso3:KOR", "iso3:GTM"]
    assert iso3_tags("East Asia; Unknown") == []


def test_free_text_matches_whole_names_without_counting_embedded_countries():
    assert countries_in_text("Equatorial Guinea and Kenyan exports.") == ["GNQ"]
    assert countries_in_text("Guinea and Equatorial Guinea.") == ["GNQ", "GIN"]
    assert countries_in_text("Kenya, KENYA.") == ["KEN"]
    assert countries_in_text(None) == []
    assert countries_in_text("") == []
