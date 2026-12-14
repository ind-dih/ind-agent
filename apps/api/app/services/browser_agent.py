"""Browser Agent capability: read-only fetch/extract of public pages.

First release rules: public http(s) pages only, no signed-in sessions, no
form submission, no purchases/publishing/data changes. Every fetch is
SSRF-guarded (private/loopback/link-local/reserved addresses are blocked,
including after redirects), time-bounded, and size-capped. Sessions are
isolated by run: a fresh httpx client (no shared cookies) per invocation.
"""
import asyncio
import ipaddress
import socket
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from ..config import get_settings


class BrowserFetchError(Exception):
    """Navigation/extraction failure; surfaced as a worker event."""


@dataclass
class BrowserPage:
    url: str
    title: str
    text: str
    status_code: int = 200


@dataclass
class BrowserResult:
    pages: list[BrowserPage] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)  # [{url, error}]


def _is_blocked_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return (
        addr.is_private or addr.is_loopback or addr.is_link_local
        or addr.is_multicast or addr.is_reserved or addr.is_unspecified
    )


async def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        raise BrowserFetchError(f'Blocked URL scheme: {parsed.scheme or "(none)"}')
    host = parsed.hostname
    if not host:
        raise BrowserFetchError('URL has no host')
    if host in ('localhost',) or host.endswith('.local') or host.endswith('.internal'):
        raise BrowserFetchError(f'Blocked non-public host: {host}')
    try:
        ipaddress.ip_address(host)
        if _is_blocked_ip(host):
            raise BrowserFetchError(f'Blocked non-public address: {host}')
        return
    except ValueError:
        pass  # hostname; resolve below
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, parsed.port or (443 if parsed.scheme == 'https' else 80),
                                       proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise BrowserFetchError(f'Could not resolve {host}: {exc}') from exc
    if not infos:
        raise BrowserFetchError(f'Could not resolve {host}')
    for info in infos:
        ip = info[4][0]
        if _is_blocked_ip(ip):
            raise BrowserFetchError(f'Blocked {host}: resolves to non-public address {ip}')


def extract_page(url: str, html: str, status_code: int = 200) -> BrowserPage:
    soup = BeautifulSoup(html, 'html.parser')
    title = soup.title.get_text(strip=True) if soup.title else ''
    for tag in soup(['script', 'style', 'noscript', 'nav', 'footer', 'header']):
        tag.decompose()
    text = '\n'.join(line.strip() for line in soup.get_text('\n').splitlines() if line.strip())
    return BrowserPage(url=url, title=title, text=text[:20000], status_code=status_code)


async def fetch_page(url: str, *, timeout: float | None = None,
                     max_bytes: int | None = None) -> BrowserPage:
    """Fetch one public page (GET only) and extract title + readable text."""
    settings = get_settings()
    timeout = timeout or settings.swarm_browser_timeout_seconds
    max_bytes = max_bytes or settings.swarm_browser_max_bytes
    current = url
    # Fresh client per call: no cookies/session shared across runs or workers.
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                 trust_env=False) as client:
        for _ in range(6):
            await _validate_public_url(current)
            try:
                async with client.stream('GET', current, headers={
                    'User-Agent': 'AribhumiBrowserAgent/0.1 (+read-only)',
                    'Accept': 'text/html,application/xhtml+xml,text/plain',
                }) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get('location')
                        if not location:
                            raise BrowserFetchError(f'Redirect without Location from {current}')
                        current = str(httpx.URL(current).join(location))
                        continue
                    if resp.status_code >= 400:
                        raise BrowserFetchError(f'HTTP {resp.status_code} for {current}')
                    ctype = resp.headers.get('content-type', '')
                    if ctype and not any(t in ctype for t in ('html', 'text/plain', 'xhtml')):
                        raise BrowserFetchError(f'Unsupported content type {ctype} for {current}')
                    body = b''
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            raise BrowserFetchError(f'Page exceeds {max_bytes} bytes: {current}')
                    html = body.decode(resp.encoding or 'utf-8', errors='replace')
                    return extract_page(current, html, resp.status_code)
            except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
                raise BrowserFetchError(f'Navigation failed for {current}: {exc}') from exc
    raise BrowserFetchError(f'Too many redirects for {url}')


async def browse_urls(urls: list[str], *, fetcher=None, on_event=None) -> BrowserResult:
    """Fetch up to the configured page cap; failures are collected, not dropped.

    ``fetcher`` is the test seam (async callable url -> BrowserPage).
    ``on_event`` optionally receives progress dicts (page fetched / failed).
    """
    settings = get_settings()
    fetch = fetcher or fetch_page
    result = BrowserResult()
    for url in urls[: settings.swarm_browser_max_pages_per_worker]:
        try:
            page = await fetch(url)
            result.pages.append(page)
            if on_event:
                await on_event({'url': page.url, 'title': page.title, 'status': 'fetched'})
        except Exception as exc:  # surfaced, never silently dropped
            failure = {'url': url, 'error': str(exc)}
            result.failures.append(failure)
            if on_event:
                await on_event({**failure, 'status': 'failed'})
    return result
