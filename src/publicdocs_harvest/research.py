"""publicdocs-research: ask a corpusminder account to run web research into a forum topic.

The opt-in "corpusminder-direct" path. Instead of fetching anything here, this sends the queries to
corpusminder's research-pack API; corpusminder runs the searches, attaches the hits to the topic as
pending entries for human accept/reject review, and does the cleanup, caching and analysis itself.

  publicdocs-research --config targets.toml --target my-corpusminder --forum 12 --topic 345 \\
      --query "natural capital accounting" --query "public investment management"

Uses the same targets.toml as publicdocs-send (a target with type = "corpusminder"). The forum must allow
API research; corpusminder answers 503 when that is switched off and 429 when the account's daily search
quota is used up.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

from .http import HttpError, post


def run_research(
    url: str,
    api_key: str,
    forum: int,
    topic: int,
    queries: list[str],
    count: int | None = None,
    pages: int | None = None,
    goggle: str | None = None,
    reading_list_id: int | None = None,
    target_corpus_id: int | None = None,
) -> dict:
    body: dict = {"queries": queries}
    for field, val in (
        ("count", count),
        ("pages", pages),
        ("goggle", goggle),
        ("readingListId", reading_list_id),
        ("targetCorpusId", target_corpus_id),
    ):
        if val is not None:
            body[field] = val
    resp = post(f"{url.rstrip('/')}/api/forums/{forum}/research-packs/{topic}/searches",
                json.dumps(body).encode(),
                {"Content-Type": "application/json", "Accept": "application/json",
                 "Authorization": f"Bearer {api_key}"},
                retries=1)  # corpusminder answers 429/503 for "quota used up" / "research off": not transient
    return json.loads(resp or b"{}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", required=True, help="targets TOML file")
    p.add_argument("--target", required=True, help="a corpusminder target in the config")
    p.add_argument("--forum", type=int, required=True, help="forum id")
    p.add_argument("--topic", type=int, required=True, help="topic id inside that forum")
    p.add_argument("--query", action="append", help="repeatable")
    p.add_argument("--queries-file", help="one query per line")
    p.add_argument("--count", type=int, help="results per query, 1-20 (server default 20)")
    p.add_argument("--pages", type=int, help="pages per query, 1-5")
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--goggle", help="Brave Goggle URL or inline .goggle text")
    scope.add_argument("--goggle-file", help="UTF-8 .goggle file to send in goggle")
    scope.add_argument("--reading-list-id", type=int, help="corpusminder reading list id")
    p.add_argument("--target-corpus-id", type=int, help="target corpus id")
    a = p.parse_args(argv)
    if a.count is not None and not 1 <= a.count <= 20:
        p.error("--count must be between 1 and 20")
    if a.pages is not None and not 1 <= a.pages <= 5:
        p.error("--pages must be between 1 and 5")
    cfg = tomllib.loads(Path(a.config).read_text(encoding="utf-8")).get("targets", {}).get(a.target)
    if not cfg or cfg.get("type") != "corpusminder":
        raise SystemExit(f"{a.target!r} is not a corpusminder target in {a.config}")
    key = os.environ.get(cfg["api_key_env"])
    if not key:
        raise SystemExit(f"set {cfg['api_key_env']} to a corpusminder API key")
    queries = list(a.query or [])
    if a.queries_file:
        queries += [q.strip() for q in Path(a.queries_file).read_text(encoding="utf-8").splitlines() if q.strip()]
    if not queries:
        raise SystemExit("give --query and/or --queries-file")
    goggle = Path(a.goggle_file).read_text(encoding="utf-8") if a.goggle_file else a.goggle
    try:
        result = run_research(
            cfg["url"],
            key,
            a.forum,
            a.topic,
            queries,
            count=a.count,
            pages=a.pages,
            goggle=goggle,
            reading_list_id=a.reading_list_id,
            target_corpus_id=a.target_corpus_id,
        )
    except HttpError as e:
        hint = {503: "API research is switched off on that corpusminder (or for that forum)",
                429: "daily search quota used up; try tomorrow",
                403: "this key may not research in that forum",
                404: "no such forum/topic, or not visible to this key"}.get(e.status, "")
        print(f"{e}\n{hint}".rstrip(), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
