"""HTTP for the tool: one honest bot name, robots.txt obeyed, a polite gap between requests to the same host."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from email.message import Message
from urllib.parse import unquote, urlsplit

import httpx
from protego import Protego

from . import __version__

USER_AGENT = f"Mozilla/5.0 (compatible; DryRunDocumentReader/{__version__}; +https://apify.com/dryrunstudio)"
ROBOTS_AGENT = "DryRunDocumentReader"
MIN_GAP = 0.5             # seconds between two requests to the same host, at least
MAX_CRAWL_DELAY = 10.0    # a robots.txt that asks for more than this is honoured at this value; the run would stall
BLOCK_MARKERS = ("just a moment...", "attention required", "cf-chl-", "challenge-platform", "captcha-delivery",
                 "px-captcha", "access denied", "request unsuccessful. incapsula", "verify you are human")
CHALLENGE_MARKERS = ("<title>just a moment...</title>", "verify you are human", "px-captcha", "captcha-delivery",
                     "cf-chl-", "challenge-platform")


@dataclass
class Download:
    url: str                      # the address finally read, after redirects
    status: int = 0
    body: bytes = b""
    content_type: str = ""        # lower case, without parameters
    charset: str = ""
    file_name: str = ""
    error: str = ""               # "robots", "timeout", "no connection", "certificate problem", "too large", ...
    blocked: bool = False
    headers: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.error and not self.blocked and 200 <= self.status < 300


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def file_name_of(url: str, disposition: str = "") -> str:
    """The file name a server gives (Content-Disposition), else the last part of the address."""
    if disposition:
        message = Message()
        message["content-disposition"] = disposition
        name = message.get_filename()
        if name:
            return name.strip().strip('"').replace("/", "_").replace("\\", "_")[:200]
    path = unquote(urlsplit(url).path)
    return path.rstrip("/").rsplit("/", 1)[-1][:200]


def looks_blocked(status: int, content_type: str, body: bytes) -> bool:
    if status in (403, 406, 429):
        return True
    if "html" not in content_type and not body[:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        return False
    head = body[:6000].decode("utf-8", "ignore").lower()
    if status in (401, 503) and any(mark in head for mark in BLOCK_MARKERS):
        return True
    return len(body) < 30_000 and any(mark in head for mark in CHALLENGE_MARKERS)


class Net:
    """One shared client. `get` checks robots.txt (when asked to), waits its turn for the host, then downloads."""

    def __init__(self, respect_robots: bool = True, timeout: float = 60.0, concurrency: int = 10) -> None:
        self.respect_robots = respect_robots
        self.client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en,*;q=0.5"},
            timeout=httpx.Timeout(timeout, connect=10.0),
            limits=httpx.Limits(max_connections=max(10, concurrency * 2), max_keepalive_connections=20),
            follow_redirects=True, max_redirects=8)
        self._robots: dict[str, Protego | None] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._next_slot: dict[str, float] = {}

    async def close(self) -> None:
        await self.client.aclose()

    async def _rules(self, origin: str) -> Protego | None:
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self._robots:
                await self._wait_turn(origin, MIN_GAP)
                page = await self._fetch(origin + "/robots.txt", 500_000, "text/plain,*/*;q=0.5")
                text = page.body.decode("utf-8", "ignore")
                usable = page.status == 200 and not page.error and "<html" not in text[:500].lower()
                # A missing or unreadable robots.txt means no rules (RFC 9309 for 4xx), as products 1 and 2 read it.
                self._robots[origin] = Protego.parse(text) if usable else None
        return self._robots[origin]

    async def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        rules = await self._rules(origin_of(url))
        return True if rules is None else rules.can_fetch(url, ROBOTS_AGENT)

    def _gap(self, origin: str) -> float:
        rules = self._robots.get(origin)
        delay = None
        if rules is not None:
            try:
                delay = rules.crawl_delay(ROBOTS_AGENT)
            except Exception:
                delay = None
        return min(MAX_CRAWL_DELAY, max(MIN_GAP, float(delay or 0)))

    async def _wait_turn(self, origin: str, gap: float) -> None:
        lock = self._host_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            wait = self._next_slot.get(origin, 0.0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_slot[origin] = time.monotonic() + gap

    async def get(self, url: str, *, max_bytes: int = 50_000_000, accept: str = "*/*") -> Download:
        if not await self.allowed(url):
            return Download(url, error="robots")
        origin = origin_of(url)
        for attempt in range(2):
            await self._wait_turn(origin, self._gap(origin))
            got = await self._fetch(url, max_bytes, accept)
            if got.status == 429 and attempt == 0:
                await asyncio.sleep(5)            # one polite retry after a "slow down"
                continue
            break
        if got.url and origin_of(got.url) != origin and not await self.allowed(got.url):
            return Download(got.url, got.status, error="robots")     # redirected somewhere that asks us to stay out
        return got

    async def _fetch(self, url: str, max_bytes: int, accept: str) -> Download:
        try:
            async with self.client.stream("GET", url, headers={"Accept": accept}) as response:
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > max_bytes:
                    return Download(str(response.url), response.status_code, error="too large")
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > max_bytes:
                        return Download(str(response.url), response.status_code, error="too large")
                body = b"".join(chunks)
                raw_type = response.headers.get("content-type", "")
                content_type = raw_type.split(";")[0].strip().lower()
                match = re.search(r"charset\s*=\s*\"?([\w\-]+)", raw_type, re.I)
                return Download(str(response.url), response.status_code, body, content_type,
                                match.group(1) if match else "",
                                file_name_of(str(response.url), response.headers.get("content-disposition", "")),
                                blocked=looks_blocked(response.status_code, content_type, body),
                                headers={k.lower(): v for k, v in response.headers.items()})
        except httpx.TimeoutException:
            return Download(url, error="timeout")
        except httpx.TooManyRedirects:
            return Download(url, error="too many redirects")
        except httpx.HTTPError as exc:
            return Download(url, error="certificate problem" if "certificate" in str(exc).lower() else "no connection")
        except Exception as exc:          # a broken server must never stop the whole run
            return Download(url, error=type(exc).__name__)
