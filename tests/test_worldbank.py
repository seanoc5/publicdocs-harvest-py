from publicdocs_harvest.sources.worldbank import manifest_entry


def test_manifest_entry_tags_and_title():
    rec = {
        "id": "123",
        "topic": "natural capital",
        "docty": "Policy Note",
        "country": "Kenya",
        "date": "2024-05-01T00:00:00Z",
        "url": "https://documents.worldbank.org/x",
        "title": "  A   Note\non Wealth ",
        "sha256": "ab" * 32,
    }
    entry = manifest_entry(rec, "files/wb-123.pdf")
    assert entry["path"] == "files/wb-123.pdf"
    assert entry["title"] == "A Note on Wealth"
    assert entry["provenance"] == "third-party"
    assert "source:worldbank" in entry["tags"]
    assert "year:2024" in entry["tags"]
    assert "country:Kenya" in entry["tags"]
