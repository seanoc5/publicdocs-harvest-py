import io
import json
import zipfile
from dataclasses import replace

from publicdocs_harvest.bundle import split_oversized, write_zip
from publicdocs_harvest.items import load_items


def test_split_oversized_keeps_the_boundary_and_input_order(wb_folder):
    first, second = load_items(wb_folder, "worldbank")
    larger = replace(first, size=first.size + 1)
    smaller = replace(second, size=first.size - 1)
    items = [first, larger, smaller]
    assert split_oversized(items, None) == (items, [])
    assert split_oversized(items, first.size) == ([first, smaller], [larger])


def test_stored_zip_matches_manifest_paths_and_contents(wb_folder):
    items = load_items(wb_folder, "worldbank")
    stream = io.BytesIO()
    write_zip(items, stream)

    with zipfile.ZipFile(stream) as archive:
        assert sorted(archive.namelist()) == sorted(["manifest.jsonl", *(item.entry["path"] for item in items)])
        assert all(info.compress_type == zipfile.ZIP_STORED for info in archive.infolist())
        rows = [json.loads(line) for line in archive.read("manifest.jsonl").splitlines()]
        assert rows == [item.entry for item in items]
        for item in items:
            assert archive.read(item.entry["path"]) == item.file.read_bytes()
