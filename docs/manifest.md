# Bundle manifest format

A bundle is a zip with `manifest.jsonl` at its root and the harvested files beside it. Each line describes one file:

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | stable id, `<source>:<publisher id>` (e.g. `worldbank:40008126`); the same document gets the same id on every run and every target |
| `path` | yes | path of the file inside the zip |
| `sha256` | yes | hex SHA-256 of the file bytes |
| `title` | no | the publisher's title (preferred over titles embedded in the file, which are often generic) |
| `provenance` | no | `third-party` for harvested public documents |
| `tags` | no | `key:value` facets: `id:`, `source:`, `<source>-id:`, `publisher-type:`, `harvester-type:`, `type-method:`, `family:`, `country:`, `iso3:`, `year:`, `topic:`, `url:` |

Four tags need a note:

- `id:<source>:<publisher id>` repeats the top-level `id` (every source emits it). corpusminder's intake ignores the `id` field (it keeps only `path`, `sha256`, `title`, `provenance`, `tags`), so the tag is how the stable id survives intake.
- `iso3:<CODE>` is the ISO 3166-1 alpha-3 country code, added beside `country:` where a source knows the country (World Bank today). It comes from the table in `src/publicdocs_harvest/countries.py`; a multi-country value (or a regional ADB strategy's member list) gets one `iso3:` tag per recognised country, and region or unrecognised names get none (never a guess).
- Document type comes in two provenances, never mixed. `publisher-type:<value>` is the publisher's own type field, verbatim (World Bank `docty`, GovInfo `docClass`, ADB document Series). `harvester-type:<value>` is a type the harvester inferred or assigned (IMF: from Crossref titles; UNDP NHDR and OECD Economic Surveys: fixed by the crawl; UN country teams: from the title), always with `type-method:<id>` naming the method (`imf-title-v1`, `undp-nhdr-fixed-v1`, `oecd-surveys-fixed-v1`, `un-country-teams-title-v1`) so a consumer can tell our guesses from the publisher's metadata. A source emits one or the other; there is no plain `docty:` tag. The `docty` field in `meta.jsonl` is unchanged.
- `family:<name>` is the cross-source document family of the entry's document type (World Bank, IMF, UNDP NHDR, OECD Economic Surveys, UN country teams, ADB), from the editable crosswalk `docs/doc-families.csv`; a type the crosswalk does not list gets `family:unmapped`. It is meant as a loose filter, and the families are a draft for domain experts to correct (see the README section "Document families and coverage").

corpusminder dedups documents on (corpus, `path`), so the zip path must stay stable for a given document across runs.

Consumers should ignore fields they don't know, so new fields can be added without breaking older readers.
