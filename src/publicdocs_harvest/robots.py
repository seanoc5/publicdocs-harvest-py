"""Shared robots.txt check (used by the brave and worldbank sources)."""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

from .http import USER_AGENT


class Robots:
    """robots.txt check per host, fetched with this project's User-Agent.

    Python's RobotFileParser.read() sends its own default User-Agent, which some hosts refuse (403) and
    RobotFileParser then treats as "disallow everything". So fetch it ourselves: 404/410 or unreachable
    means allowed (the usual crawler convention), 401/403 means not allowed, 200 is parsed.
    """

    def __init__(self):
        self.cache: dict[str, urllib.robotparser.RobotFileParser | bool] = {}

    def _load(self, host: str) -> urllib.robotparser.RobotFileParser | bool:
        req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read(512 * 1024).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code not in (401, 403)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return True
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(text.splitlines())
        return rp

    def allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self.cache:
            self.cache[host] = self._load(host)
        rule = self.cache[host]
        return rule if isinstance(rule, bool) else rule.can_fetch(USER_AGENT, url)
