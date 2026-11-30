# Bundle manifest format

A bundle is a zip with `manifest.jsonl` at its root and the harvested files beside it. Each line describes one file:

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | stable id, `<source>:<publisher id>` (e.g. `worldbank:40008126`); the same document gets the same id on every run and every target |
| `path` | yes | path of the file inside the zip |
| `sha256` | yes | hex SHA-256 of the file bytes |
| `title` | no | the publisher's title (preferred over titles embedded in the file, which are often generic) |
| `provenance` | no | `third-party` for harvested public documents |
| `tags` | no | `key:value` facets: `id:`, `source:`, `<source>-id:`, `docty:`, `country:`, `iso3:`, `year:`, `topic:`, `url:` |

Two tags need a note:

- `id:<source>:<publisher id>` repeats the top-level `id` (every source emits it). corpusminder's intake ignores the `id` field (it keeps only `path`, `sha256`, `title`, `provenance`, `tags`), so the tag is how the stable id survives intake.
- `iso3:<CODE>` is the ISO 3166-1 alpha-3 country code, added beside `country:` where a source knows the country (World Bank today). It comes from the table in `src/publicdocs_harvest/countries.py`; a multi-country value gets one `iso3:` tag per recognised country, and region or unrecognised names get none (never a guess).

corpusminder dedups documents on (corpus, `path`), so the zip path must stay stable for a given document across runs.

Consumers should ignore fields they don't know, so new fields can be added without breaking older readers.
