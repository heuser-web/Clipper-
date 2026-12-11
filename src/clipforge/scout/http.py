"""A slow, honest HTTP client for public marketplace pages.

- Identifies itself with a plain user-agent (no browser impersonation).
- Obeys robots.txt (both marketplaces disallow /api/, so we only read public pages).
- Waits between requests and backs off on 429/5xx.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from ..errors import ClipForgeError, TransientError

log = logging.getLogger(__name__)


class FetchError(ClipForgeError):
    pass


class Robots:
    """robots.txt per RFC 9309: the longest matching rule wins, and Allow wins a tie.

    (urllib.robotparser applies the first matching line instead, so a file that starts with
    `Allow: /` - as contentrewards.com's does - would wrongly allow its `Disallow: /api/`.)
    """

    def __init__(self, text: str, user_agent: str) -> None:
        token = user_agent.split("/")[0].strip().lower()
        groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        in_agents = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (p.strip() for p in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not in_agents and (agents or rules):
                    groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
                in_agents = True
            elif key in ("allow", "disallow"):
                rules.append((key == "allow", value))
                in_agents = False
        if agents or rules:
            groups.append((agents, rules))
        mine = [r for a, rs in groups if token in a for r in rs]
        self.rules = mine if mine else [r for a, rs in groups if "*" in a for r in rs]

    @staticmethod
    def _matches(pattern: str, path: str) -> bool:
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        rx = ".*".join(re.escape(part) for part in body.split("*")) + ("$" if anchored else "")
        return re.match(rx, path) is not None

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: tuple[int, bool] | None = None
        for allow, pattern in self.rules:
            if not pattern or not self._matches(pattern, path):
                continue
            if best is None or len(pattern) > best[0] or (len(pattern) == best[0] and allow):
                best = (len(pattern), allow)
        return best is None or best[1]


class Fetcher(Protocol):
    def get(self, url: str) -> str: ...


class PoliteFetcher:
    def __init__(
        self,
        user_agent: str,
        delay_s: float = 1.5,
        retries: int = 3,
        timeout_s: float = 30.0,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.user_agent = user_agent
        self._sleep = sleep
        self.delay_s = delay_s
        self.retries = retries
        self._client = client or httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "text/html,application/xml"},
            timeout=timeout_s,
            follow_redirects=True,
        )
        self._robots: dict[str, Robots | None] = {}
        self._last = 0.0
        self.requests = 0

    def _wait(self) -> None:
        gap = time.monotonic() - self._last
        if gap < self.delay_s:
            self._sleep(self.delay_s - gap)
        self._last = time.monotonic()

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            rp: Robots | None = None  # no robots.txt (4xx): everything allowed
            try:
                self._wait()
                r = self._client.get(f"{origin}/robots.txt")
            except httpx.HTTPError as e:
                raise TransientError(f"robots.txt for {origin} unreachable: {e}") from e
            if r.status_code >= 500:
                raise TransientError(f"robots.txt for {origin}: HTTP {r.status_code}")
            if r.status_code < 400:
                rp = Robots(r.text, self.user_agent)
            self._robots[origin] = rp
        rp = self._robots[origin]
        return rp is None or rp.allowed(url)

    def get(self, url: str) -> str:
        if not self._allowed(url):
            raise FetchError(f"robots.txt disallows {url}")
        delay = 5.0
        for attempt in range(self.retries + 1):
            self._wait()
            self.requests += 1
            try:
                r = self._client.get(url)
            except httpx.HTTPError as e:
                err: Exception = TransientError(f"{url}: {e}")
            else:
                if r.status_code == 200:
                    return r.text
                if r.status_code not in (408, 429) and r.status_code < 500:
                    raise FetchError(f"{url}: HTTP {r.status_code}")
                err = TransientError(f"{url}: HTTP {r.status_code}")
                ra = r.headers.get("Retry-After", "")
                if ra.isdigit():
                    delay = max(delay, min(float(ra), 120.0))
            if attempt < self.retries:
                log.info("retrying in %.0fs: %s", delay, err)
                self._sleep(delay)
                delay *= 2
        raise err

    def close(self) -> None:
        self._client.close()
