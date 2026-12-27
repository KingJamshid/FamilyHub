"""Web tools: search (Google Programmable Search) and page fetch (BUILD_SPEC §11, §43).

Everything returned is external, untrusted content.

`web.fetch` defends against server-side request forgery: a prompt-injected page or
message must not be able to make Jarvis fetch addresses on the home network, the PC
itself, or cloud metadata endpoints. Only http(s) on standard ports is allowed, every
resolved address must be public, redirects are re-checked hop by hop, and size and time
are capped.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import Field

from app.tenancy.catalogue import P
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

SEARCH_URL = "https://www.googleapis.com/customsearch/v1"
MAX_FETCH_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
MAX_TEXT_CHARS = 5000
USER_AGENT = "Jarvis-family-assistant/0.1"


class BlockedAddressError(Exception):
    pass


# --- Search -------------------------------------------------------------------------


class SearchArgs(ToolArgs):
    query: str = Field(min_length=2, max_length=200, description="What to search the web for")


async def _search_configured(tool_ctx: ToolContext) -> bool:
    s = tool_ctx.settings
    return bool(s.google_search_api_key.get_secret_value() and s.google_search_engine_id)


async def search(tool_ctx: ToolContext, args: SearchArgs) -> ToolResult:
    settings = tool_ctx.settings
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                SEARCH_URL,
                params={
                    "key": settings.google_search_api_key.get_secret_value(),
                    "cx": settings.google_search_engine_id,
                    "q": args.query,
                    "num": 5,
                    "safe": "active" if tool_ctx.ctx.is_child else "off",
                },
            )
    except httpx.HTTPError:
        return ToolResult.error("SEARCH_UNAVAILABLE", "Web search is unavailable right now.")
    if response.status_code == 429:
        return ToolResult.error("SEARCH_QUOTA", "The daily web search allowance has been used up.")
    if response.status_code >= 400:
        return ToolResult.error("SEARCH_FAILED", "Web search failed.")
    items = response.json().get("items", [])
    if not items:
        return ToolResult(True, "No results.")
    lines = [
        f"{i}. {item.get('title', '')}\n   {item.get('link', '')}\n   {item.get('snippet', '')}"
        for i, item in enumerate(items[:5], start=1)
    ]
    return ToolResult(True, "\n".join(lines))


WEB_SEARCH = ToolDefinition(
    name="web.search",
    version=1,
    description=(
        "Search the web for current information (news, opening times, facts). Returns titles,"
        " links and snippets."
    ),
    input_model=SearchArgs,
    handler=search,
    permissions=(P.WEB_SEARCH,),
    risk=Risk.LOW,
    available=_search_configured,
    autonomous=True,
    data_scopes=("internet",),
    summarise=lambda a: f"Search the web for “{a.query}”",
)


# --- Fetch --------------------------------------------------------------------------


class FetchArgs(ToolArgs):
    url: str = Field(min_length=8, max_length=2000, description="The full http(s) URL to read")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def check_url(url: str) -> None:
    """Raise BlockedAddressError unless the URL points only at public internet addresses."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedAddressError("Only http and https web addresses can be fetched.")
    if parts.username or parts.password:
        raise BlockedAddressError("Addresses with credentials aren't allowed.")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise BlockedAddressError("Only standard web ports are allowed.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise BlockedAddressError("That address couldn't be found.") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses or not all(_is_public(a) for a in addresses):
        raise BlockedAddressError("That address is on a private network and can't be fetched.")


async def check_host(host: str, port: int, allowed_ports: tuple[int, ...]) -> None:
    """Like check_url, for non-web services (IMAP, SMTP): public addresses and the
    expected ports only."""
    if port not in allowed_ports:
        raise BlockedAddressError(f"Port {port} isn't allowed here.")
    if not host or any(c in host for c in "/@: \\"):
        raise BlockedAddressError("That isn't a server name.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise BlockedAddressError("That server couldn't be found.") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses or not all(_is_public(a) for a in addresses):
        raise BlockedAddressError("That server is on a private network.")


def _page_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "form"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    text = " ".join(soup.get_text(" ").split())
    return title, text


async def fetch(tool_ctx: ToolContext, args: FetchArgs) -> ToolResult:
    url = args.url
    try:
        async with httpx.AsyncClient(
            timeout=10.0, follow_redirects=False, headers={"User-Agent": USER_AGENT}
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                await check_url(url)
                async with client.stream("GET", url) as response:
                    if response.is_redirect and "location" in response.headers:
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.status_code >= 400:
                        return ToolResult.error(
                            "FETCH_FAILED", f"The page returned {response.status_code}."
                        )
                    kind = response.headers.get("content-type", "").split(";")[0].strip()
                    if kind not in ("text/html", "text/plain", "application/xhtml+xml"):
                        return ToolResult.error("UNSUPPORTED", "That isn't a web page I can read.")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_FETCH_BYTES:
                            break
                    text = body[:MAX_FETCH_BYTES].decode(
                        response.encoding or "utf-8", errors="replace"
                    )
                    if kind == "text/plain":
                        return ToolResult(True, f"{url}\n\n{text[:MAX_TEXT_CHARS]}")
                    title, page = _page_text(text)
                    return ToolResult(True, f"{title}\n{url}\n\n{page[:MAX_TEXT_CHARS]}")
            return ToolResult.error("TOO_MANY_REDIRECTS", "The page redirected too many times.")
    except BlockedAddressError as exc:
        return ToolResult.error("BLOCKED_ADDRESS", str(exc))
    except httpx.HTTPError:
        return ToolResult.error("FETCH_FAILED", "I couldn't load that page.")


WEB_FETCH = ToolDefinition(
    name="web.fetch",
    version=1,
    description="Read the text of a public web page, given its full URL.",
    input_model=FetchArgs,
    handler=fetch,
    permissions=(P.WEB_BROWSE,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("internet",),
    summarise=lambda a: f"Read {a.url}",
)
