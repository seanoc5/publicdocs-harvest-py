# CLAUDE.md

Python harvesters for published public documents. Open-source (Apache-2.0); never commit secrets, API keys, host names, private corpus ids or research-focus notes.

- Check before pushing: `uv run ruff check . && uv run pytest -q`.
- One module per source under `src/publicdocs_harvest/sources/`; output is `files/` + `meta.jsonl` in the source's folder, bundles follow `docs/manifest.md`.
- Official API first, HTML crawl only without one; respect robots.txt and per-site delays; User-Agent stays the project one.
- Stable ids: `<source>:<publisher id>`, never local paths or sequence numbers.
- Downloaded files are untrusted: extraction must not run in-process with anything that matters, and tests never hit the network.
- `sources/brave.py` stays simple on purpose: plain GET, save as-is, metadata line. No readability/boilerplate removal, rendering, or caching; that belongs in the target system. Push back on changes that grow it.
- `publicdocs-research` is a thin client over a corpusminder API; keep it thin.
