from publicdocs_harvest.sources import imf


def test_matches_country_fuzzy_results_filtered():
    assert imf.matches_country("Bolivia", "Bolivia")
    assert imf.matches_country("Bolivia: 2021 Article IV Consultation-Press Release", "Bolivia")
    assert not imf.matches_country("Fix vs. Float: Evaluating Bolivia", "Bolivia")
    assert not imf.matches_country("Bolivia and Peru", "Bolivia")


def test_doc_type():
    assert imf.doc_type("Brazil: Selected Issues") == "Selected Issues"
    assert imf.doc_type("India: 2021 Article IV Consultation-Press Release; Staff Report") == "Article IV"
    assert imf.doc_type("Bolivia") == "Country Report"


def test_urls_and_report_number():
    item = {"resource": {"primary": {"URL": "https://elibrary.imf.org/view/journals/002/2021/180/002.2021.issue-180-en.xml?cid=1"}}}
    land = imf.landing_url(item)
    assert land.endswith("issue-180-en.xml")
    assert imf.pdf_url(land) == "https://elibrary.imf.org/downloadpdf/journals/002/2021/180/002.2021.issue-180-en.xml"
    assert imf.report_no(land) == "CR/21/180"
    assert imf.pdf_url(None) is None


def test_issued_date_and_manifest_entry():
    assert imf.issued_date({"issued": {"date-parts": [[2025, 6]]}}) == "2025-06"
    rec = {"id": "10.5089/x.002", "title": "Bolivia", "docty": "Country Report", "country": "Bolivia",
           "date": "2025-06", "repnb": "CR/25/116", "url": "https://elibrary.imf.org/a", "sha256": "ab" * 32}
    e = imf.manifest_entry(rec, "f.pdf")
    assert "id:imf:10.5089/x.002" in e["tags"] and "year:2025" in e["tags"] and "report-no:CR/25/116" in e["tags"]
    assert "iso3:BOL" in e["tags"]
