# publicdocs-harvest-py

Polite, metadata-rich harvesters for **published public documents**: policy papers, country reports, research and government publications. Each harvester collects the original files plus a manifest (title, source id, document type, country, year, landing URL, checksum) that any search or analysis system can ingest.

## Why Python

This is a Python project on purpose, even though its first consumer ([corpusminder](#consumers)) is a Spring Boot/Kotlin app. Crawling and document extraction are where Python's tooling is strongest (Scrapy, PDF and Office extractors, quick per-site scripts). Keeping them in a separate process also means a malformed or hostile file crashes a harvester, not the application that analyses the content.

## Principles

- **Use the official API first.** When a publisher offers a search or documents API (the World Bank's Documents & Reports API, for example), use it. Crawl HTML only where no API exists. One aim of this project is to show publishers what a good public search API makes possible.
- **Be a good citizen.** Respect `robots.txt`, keep per-site delays, identify the harvester in the User-Agent, and resume rather than re-download.
- **Keep provenance.** Every file carries its source, the source's own id and its landing URL, so anything built on top can cite it.
- **Open access tooling.** Harvesters live here, in the open. What a consumer does with the content (search, analysis) is the consumer's business.

## Sources

| Source | Module | Method | Status |
|---|---|---|---|
| World Bank Documents & Reports | `sources/worldbank.py` | official API (no key) | working |
| IMF | — | Scrapy | planned |
| US government | — | API / Scrapy | planned |
| Search-engine discovery (Brave) | — | Brave Search API | planned |

Adding a source: one module under `src/publicdocs_harvest/sources/` that writes `files/` and `meta.jsonl` into its output folder and produces manifest entries in the shared format ([docs/manifest.md](docs/manifest.md)).

## Usage

```bash
uv sync
uv run publicdocs-worldbank fetch  --out ./data/worldbank --limit 50
uv run publicdocs-worldbank bundle --out ./data/worldbank
```

`fetch` is resumable; `bundle` writes zip files with a `manifest.jsonl` at the root.

### Sending to a target

`publicdocs-send` delivers a source folder to one target named in a TOML config. Each target keeps its own ledger (`sent-<target>.jsonl` beside `meta.jsonl`), so a re-run sends only new or changed files, and a target that is down only delays that target.

```toml
# targets.toml -- keep it out of version control if it names private hosts
[targets.local-solr]          # any Solr with the extracting handler (Solr Cell)
type = "solr"
url = "http://localhost:8983/solr/publicdocs"

[targets.my-corpusminder]     # a corpusminder account, via its bundle intake API
type = "corpusminder"
url = "https://corpusminder.example.org"
corpus = "policy-docs"
api_key_env = "CORPUSMINDER_API_KEY"   # the variable's name, never the key
```

```bash
uv run publicdocs-send --out ./data/worldbank --source worldbank --config targets.toml --target local-solr --dry-run
```

Adding a target type: a `Sender` subclass under `src/publicdocs_harvest/send/` with its batch limits and a `send_batch` method.

## Consumers

- **corpusminder** (OconEco): ingests bundles through `POST /api/corpus`.

## Licence

Apache License 2.0; see [LICENSE](LICENSE). Harvested documents keep their publishers' own terms.
