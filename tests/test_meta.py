import json

from publicdocs_harvest.meta import read_meta


def test_missing_metadata_is_empty(tmp_path):
    assert read_meta(tmp_path / "meta.jsonl") == []


def test_blank_lines_and_refetched_records(tmp_path):
    path = tmp_path / "meta.jsonl"
    original = {"id": 1, "path": "old.pdf", "obsolete": True}
    other = {"id": 2, "path": "other.pdf"}
    latest = {"id": 1, "path": "new.pdf", "title": "Revised"}
    path.write_text("\n  \n".join(json.dumps(row) for row in (original, other, latest)) + "\n")

    assert read_meta(path) == [latest, other]
