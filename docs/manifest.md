# Bundle manifest format

A bundle is a zip with `manifest.jsonl` at its root and the harvested files beside it. Each line describes one file:

| Field | Required | Meaning |
|---|---|---|
| `path` | yes | path of the file inside the zip |
| `sha256` | yes | hex SHA-256 of the file bytes |
| `title` | no | the publisher's title (preferred over titles embedded in the file, which are often generic) |
| `provenance` | no | `third-party` for harvested public documents |
| `tags` | no | `key:value` facets: `source:`, `<source>-id:`, `docty:`, `country:`, `year:`, `topic:`, `url:` |

Consumers should ignore fields they don't know, so new fields can be added without breaking older readers.
