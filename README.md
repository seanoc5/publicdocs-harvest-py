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
| IMF country reports (Article IV, staff reports, selected issues) | `sources/imf.py` | Crossref API (no key) for DOIs and metadata; imf.org page found via Brave Search (`BRAVE_API_KEY`), PDF from that page (eLibrary blocks crawlers, see #25) | new, needs a real-host run |
| UNDP National Human Development Reports | `sources/undp_nhdr.py` | HTML listing on hdr.undp.org (no API); ~25 of 217 countries have one since 2021 | working, low coverage (see issue #34) |
| OECD Economic Surveys (one country survey per edition) | `sources/oecd_surveys.py` | Crossref API (no key) for DOIs and metadata; PDF URL from OpenAlex, else the oecd.org landing page. **Blocked for PDFs**: OECD's robots.txt disallows `/content/dam/oecd/` and the landing pages sit behind a Cloudflare challenge (see #44). 55 of 217 countries have a survey since 2021 | metadata discovery works; no PDF downloads |
| UN country teams: Cooperation Frameworks (UNSDCF) and Common Country Analyses | `sources/un_country_teams.py` | HTML publications search on each `<country>.un.org` site (Drupal, no API); a committed ISO3 to host table of 118 sites (36 sampled in #50, 82 more probed in #54, each answered one listing request); `scan` subcommand for a listing-only coverage count; id `un_country_teams:<host>:<nid>`; 5 s between requests per host; a live run found a framework or analysis since 2021 for 25 of the first 36 sites; coverage of the 118 is not yet measured (#54); the ~90-of-217 reach in #50 is an extrapolation | new |
| ADB Country Partnership Strategies (main PDF, one per strategy) | `sources/adb.py` | HTML series listing on adb.org (no API), crawled once per run, then each document page (date, Countries, PDF); id `adb:<slug>`; a regional strategy (Pacific Approach) is credited to every member country its page lists; per-document licence recorded when the page states it; 5 s between requests; stops on 403/WAF. adb.org answers Python's urllib with a Cloudflare challenge from some hosts (seen from the dev sandbox), so the first live run is still to be confirmed (#64) | new, needs a real-host run |
| US government (GovInfo: congressional reports, GAO reports) | `sources/govinfo.py` | official API (free key, `GOVINFO_API_KEY`) | working |
| Search-engine discovery (Brave) | `sources/brave.py` | Brave Search API + plain download | working, simple on purpose |

Adding a source: one module under `src/publicdocs_harvest/sources/` that writes `files/` and `meta.jsonl` into its output folder and produces manifest entries in the shared format ([docs/manifest.md](docs/manifest.md)).

## Usage

```bash
uv sync
uv run publicdocs-worldbank fetch  --out ./data/worldbank --limit 50
uv run publicdocs-worldbank bundle --out ./data/worldbank

# IMF country reports (Crossref metadata, imf.org PDFs found via Brave; needs BRAVE_API_KEY), per country
uv run publicdocs-imf fetch  --out ./data/imf --countries BOL,USA,BRA,IND,SUR --since 2021-01-01 --limit 20
uv run publicdocs-imf bundle --out ./data/imf
# Country report pull: ISO3 codes and a date window (one query per country, so --limit applies per country)
uv run publicdocs-worldbank fetch  --out ./data/worldbank --countries BOL,USA,BRA --since 2020-01-01 --until 2024-12-31 --limit 20
# Newest analytical country reports, no topic filter, English only (--lang any keeps all languages)
uv run publicdocs-worldbank fetch  --out ./data/worldbank --countries BOL,SUR --since 2021-01-01 --preset country-reports --topics "" --limit 5
# Override the document-type filter with --doc-types "Policy Note,Brief"; --list-doc-types shows the defaults.
# UNDP National Human Development Reports (HTML listing, 2 s between requests; --limit applies per country)
uv run publicdocs-undp-nhdr fetch  --out ./data/undp_nhdr --countries IRQ,BWA,ZAF --since 2021-01-01 --limit 1
uv run publicdocs-undp-nhdr bundle --out ./data/undp_nhdr
# OECD Economic Surveys (Crossref discovery; every oecd.org fetch is robots-checked, 2 s apart; --limit applies per country)
uv run publicdocs-oecd-surveys fetch  --out ./data/oecd_surveys --countries COL,AUS,BGR --since 2021-01-01 --limit 1
uv run publicdocs-oecd-surveys bundle --out ./data/oecd_surveys
# UN country teams (HTML search per <country>.un.org; robots-checked, 5 s apart per host; --limit applies per country)
uv run publicdocs-un-country-teams fetch  --out ./data/un_country_teams --countries KEN,GTM,SEN --since 2021-01-01 --limit 2
uv run publicdocs-un-country-teams scan   --since 2021-01-01 --workers 4
uv run publicdocs-un-country-teams bundle --out ./data/un_country_teams
# ADB Country Partnership Strategies (HTML listing crawled once, 5 s between requests; --limit applies per country)
uv run publicdocs-adb fetch  --out ./data/adb --countries IDN,PHL --since 2021-01-01 --limit 1
uv run publicdocs-adb bundle --out ./data/adb
```

`fetch` is resumable; `bundle` writes zip files with a `manifest.jsonl` at the root.

### US government publications (GovInfo)

```bash
export GOVINFO_API_KEY=...   # free, https://api.data.gov/signup/ ; without it DEMO_KEY allows only ~10 requests/hour
uv run publicdocs-govinfo fetch --out ./data/govinfo --limit 20                        # congressional reports (CRPT)
uv run publicdocs-govinfo fetch --out ./data/govinfo-gao --collection GAOREPORTS --limit 20
uv run publicdocs-govinfo fetch --out ./data/govinfo-bolivia --query "Bolivia" --limit 20  # only reports matching a query (Search Service)
```

`--since` (default 2023-01-01) means "modified since" for the collection listing but "published on or after that
day" with `--query`. With `--query`, each package costs one extra API request (its summary, for document class and
Congress), which matters under DEMO_KEY.

### Simple search discovery (Brave)

```bash
export BRAVE_API_KEY=...        # https://brave.com/search/api/
uv run publicdocs-brave fetch --out ./data/brave --query "natural capital accounting" \
    --goggle '$boost=3,site=worldbank.org' --count 10
```

Runs each query (optionally with up to 3 [Goggles](https://search.brave.com/help/goggles) to re-rank results), checks robots.txt, and saves each PDF, HTML or text hit as-is with its title, URL and query in `meta.jsonl`. It is **simple on purpose**: no page cleanup, no rendering, no caching. That is the job of whatever you send the files to.

### Research through a corpusminder account (optional)

If you have a corpusminder account, it can run the research itself, with page cleanup, caching, human review and analysis:

```bash
uv run publicdocs-research --config targets.toml --target my-corpusminder --forum 12 --topic 345 \
    --query "natural capital accounting" --count 10 --pages 2 --goggle-file rules.goggle \
    --target-corpus-id 4
```

corpusminder runs the searches and adds the hits to that forum topic for accept/reject review. Optional flags set result paging (`--pages`, 1–5), scope searches with a Brave Goggle (`--goggle` URL/rules or `--goggle-file`) or a corpusminder reading list (`--reading-list-id`, mutually exclusive with Goggle flags), and route accepted entries to a corpus (`--target-corpus-id`). Pick one path per topic, this or `publicdocs-brave`, so the same query isn't paid for twice.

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

### Harvest and send in one step

`publicdocs-load` is the normal way to run everything: for each registered country-driven source (World Bank, IMF, UNDP NHDR, OECD Economic Surveys, UN country teams, ADB) it runs the fetch and then, right away, sends that source's folder (`<out>/<source>/`) to the target, so the target starts processing early. It reuses `publicdocs-send`, so each target's ledger skips what it already has, and a folder with nothing new sends nothing.

```toml
# targets.toml -- placeholder values only; keep your real file out of version control
[targets.my-target]
type = "corpusminder"
url = "https://corpusminder.example.org"
corpus = "policy-docs"
api_key_env = "CORPUSMINDER_API_KEY"
```

```bash
uv run publicdocs-load --countries KEN,BOL --since 2021-01-01 --limit 1 --config targets.toml --target my-target --dry-run
uv run publicdocs-load --countries KEN,BOL --since 2021-01-01 --config targets.toml --target my-target
uv run publicdocs-load --sources worldbank,imf --countries BOL --no-send   # harvest only
```

- `--sources a,b` narrows the list; `--out` is the base folder (default `data`); `--limit` is per country, per source.
- A failed fetch or send is logged and the run moves on to the next source; the exit code is 1 if any step failed. A source that cannot download (PDFs blocked by robots.txt, a host that is unreachable) just contributes what it got.
- `publicdocs-brave` and `publicdocs-govinfo` are query-driven, so the loader skips them. A new source module must declare `LOAD` (how the loader calls it) or `LOAD_SKIP` (why it is excluded) and be listed in `sources/__init__.py`; a test fails otherwise.

## Document families and coverage

Each publisher names its document types differently (World Bank "Country Partnership Framework", IMF "Article IV", UNDP "National Human Development Report"). [`docs/doc-families.csv`](docs/doc-families.csv) is the crosswalk from those names to cross-source **families** ("macro-economic-assessment", "poverty-social", ...), so a consumer can ask "does this country have a recent report of this kind from *some* source?".

**The crosswalk is a draft for domain experts to edit.** It is a plain CSV (`source, publisher_doc_type, family, notes`); rename or split families and move rows freely, no code change needed. Types that are not listed become family `unmapped` (never dropped). Bundle manifests tag every entry `family:<name>` from this file; set `PUBLICDOCS_FAMILIES=/path/to/edited.csv` to build manifests with your copy.

Two commands answer the coverage question:

```bash
# Availability baseline: what the publishers themselves list per country since 2021 (WDS facet counts, one
# Crossref scan, the NHDR listing). No downloads; live calls at polite rates; resumable. The result is
# committed as docs/baseline.json, so you rarely need to rerun it.
uv run publicdocs-baseline --out docs/baseline.json --since 2021-01-01

# Coverage per family: countries harvested vs. available, the gap cascade (missing from the first source ->
# covered by the next -> ... -> nothing), and a country x family CSV for spreadsheets.
uv run publicdocs-coverage --data /opt/data/fand-pilot --families docs/doc-families.csv \
    --baseline docs/baseline.json --csv coverage.csv
```

`--data` holds one folder per source (`worldbank/`, `imf/`, `undp_nhdr/`), each with its `meta.jsonl` and `files/`. Because the baseline stores counts by *publisher* document type, editing the crosswalk never needs a new baseline. Candidate sources not yet queried (AfDB, ADB, IDB country documents) are listed in the baseline as "not checked".

## Consumers

- **corpusminder** (OconEco): ingests bundles through `POST /api/corpus`.

## Licence

Apache License 2.0; see [LICENSE](LICENSE). Harvested documents keep their publishers' own terms.
