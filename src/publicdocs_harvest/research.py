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


def run_research(url: str, api_key: str, forum: int, topic: int, queries: list[str], count: int | None) -> dict:
    body: dict = {"queries": queries}
    if count:
        body["count"] = count
    resp = post(f"{url.rstrip('/')}/api/forums/{forum}/research-packs/{topic}/searches",
                json.dumps(body).encode(),
                {"Content-Type": "application/json", "Accept": "application/json",
                 "Authorization": f"Bearer {api_key}"},
                retries=1)  # corpusminder answers 429/503 for "quota used up" / "research off": not transient
    return json.loads(resp or b"{}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", required=True, help="targets TOML file")
    p.add_argument("--target", required=True, help="a corpusminder target in the config")
    p.add_argument("--forum", type=int, required=True, help="forum id")
    p.add_argument("--topic", type=int, required=True, help="topic id inside that forum")
    p.add_argument("--query", action="append", help="repeatable")
    p.add_argument("--queries-file", help="one query per line")
    p.add_argument("--count", type=int, help="results per query, 1-20 (server default 20)")
    a = p.parse_args()
    cfg = tomllib.loads(Path(a.config).read_text()).get("targets", {}).get(a.target)
    if not cfg or cfg.get("type") != "corpusminder":
        raise SystemExit(f"{a.target!r} is not a corpusminder target in {a.config}")
    key = os.environ.get(cfg["api_key_env"])
    if not key:
        raise SystemExit(f"set {cfg['api_key_env']} to a corpusminder API key")
    queries = list(a.query or [])
    if a.queries_file:
        queries += [q.strip() for q in Path(a.queries_file).read_text().splitlines() if q.strip()]
    if not queries:
        raise SystemExit("give --query and/or --queries-file")
    try:
        result = run_research(cfg["url"], key, a.forum, a.topic, queries, a.count)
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
