"""On-demand calendar transport. URLs are credentials: only fixed failure codes leave this boundary."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import re
import socket
from socket import getaddrinfo
import ssl
from threading import BoundedSemaphore
import zlib
from urllib.parse import quote, unquote, urljoin, urlsplit

import h11

from core import calendar_import


MAX_LINK_BYTES = 8192
MAX_BYTES = 5_000_000
TIMEOUT_SECONDS = 10
MAX_REDIRECTS = 3
_HEADER_LIMIT = 32_768
_DNS_WORKERS = 4
_DNS_POOL = ThreadPoolExecutor(max_workers=_DNS_WORKERS, thread_name_prefix="calendar-dns")
_DNS_SLOTS = BoundedSemaphore(_DNS_WORKERS)
_REDIRECTS = {301, 302, 303, 307, 308}
# Special-purpose ranges with inconsistent is_global classifications across Python releases.
_BLOCKED = tuple(ipaddress.ip_network(net) for net in (
    "168.63.129.16/32", "192.0.0.0/24", "192.88.99.0/24",
    "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16", "3fff::/20", "fec0::/10",
))


INVALID_LINK = "invalid_link"
UNAVAILABLE = "unavailable"
TIMEOUT = "timeout"
TOO_LARGE = "too_large"
INVALID_FEED = "invalid_feed"
_ERROR_CODES = frozenset({INVALID_LINK, UNAVAILABLE, TIMEOUT, TOO_LARGE, INVALID_FEED})


class CalendarFetchError(Exception):
    def __init__(self, code):
        self.code = code if type(code) is str and code in _ERROR_CODES else UNAVAILABLE
        super().__init__(self.code)


def _public(address):
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not getattr(address, "ipv4_mapped", None)
            and not any(address in network for network in _BLOCKED))


def _clean_reference(value):
    return (isinstance(value, str) and 0 < len(value) <= MAX_LINK_BYTES
            and len(value.encode("utf-8")) <= MAX_LINK_BYTES and "\\" not in value and "#" not in value
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value))


def _request_target(parts, url):
    target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if "?" in url:
        target += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
    return target


def validate_link(url: str) -> str:
    """Validate without contacting the provider or rewriting the caller's signed URL."""
    try:
        if not _clean_reference(url):
            raise ValueError
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (parts.scheme != "https" or not host or parts.username is not None
                or len(_request_target(parts, url)) > MAX_LINK_BYTES
                or parts.port not in (None, 443) or parts.netloc.endswith(":")):
            raise ValueError
        if parts.netloc.startswith("["):
            if not re.fullmatch(r"\[[\da-fA-F:.]+\](?::[0-9]+)?", parts.netloc):
                raise ValueError
            literal = ipaddress.IPv6Address(host)
        else:
            if (len(host) > 253 or host == "localhost" or host.endswith((".localhost", ".local", ".internal"))
                    or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                               for label in host.split("."))):
                raise ValueError
            try:
                literal = ipaddress.ip_address(host)
            except ValueError:
                return url
        if _public(literal):
            return url
    except (UnicodeError, ValueError):
        pass
    raise CalendarFetchError(INVALID_LINK)


async def _lookup(host):
    # A kernel lookup can outlive the request deadline. The worker future, not its awaiter,
    # owns the slot. The bounded admission also keeps the executor's submission queue bounded.
    slots = _DNS_SLOTS
    if not slots.acquire(blocking=False):
        raise CalendarFetchError(UNAVAILABLE)
    try:
        pending = _DNS_POOL.submit(getaddrinfo, host + ".", 443, type=socket.SOCK_STREAM)
    except BaseException:
        slots.release()
        raise
    pending.add_done_callback(lambda _: slots.release())
    return await asyncio.wrap_future(pending)


async def _resolve(host):
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        # An absolute DNS name avoids the resolver's local search domains. Vet *all* answers.
        rows = await _lookup(host)
        addresses = [ipaddress.ip_address(row[4][0]) for row in rows]
    else:
        addresses = [literal]
    if not addresses or not all(_public(address) for address in addresses):
        raise CalendarFetchError(INVALID_LINK)
    return addresses


async def _connect(host, tls, deadline):
    for ip in await _resolve(host):
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        try:
            return await asyncio.open_connection(
                str(ip), 443, family=socket.AF_INET6 if ip.version == 6 else socket.AF_INET,
                flags=socket.AI_NUMERICHOST, ssl=tls, server_hostname=host, limit=_HEADER_LIMIT,
            )
        except (ssl.SSLError, TimeoutError):
            raise
        except OSError:
            continue  # The next already-validated A or AAAA record may be reachable.
    raise CalendarFetchError(UNAVAILABLE)


def _header(headers, name, default=b""):
    values = [value for key, value in headers if key == name]
    if len(values) > 1:
        raise CalendarFetchError(INVALID_FEED)
    return values[0] if values else default


async def _body(reader, protocol, headers, deadline):
    length = _header(headers, b"content-length")
    if length and int(length) > MAX_BYTES:
        raise CalendarFetchError(TOO_LARGE)
    encoding = _header(headers, b"content-encoding", b"identity").strip().lower()
    if encoding not in (b"identity", b"gzip", b"deflate"):
        raise CalendarFetchError(INVALID_FEED)
    decoder = None
    if encoding != b"identity":
        decoder = zlib.decompressobj(zlib.MAX_WBITS + 16 if encoding == b"gzip" else zlib.MAX_WBITS)

    result = bytearray()
    received = 0
    while True:
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        event = protocol.next_event()
        if event is h11.NEED_DATA:
            # Include transfer framing in the received budget and bound each allocation.
            chunk = await reader.read(min(32_768, MAX_BYTES - received + 1))
            received += len(chunk)
            if received > MAX_BYTES:
                raise CalendarFetchError(TOO_LARGE)
            protocol.receive_data(chunk)
        elif isinstance(event, h11.Data):
            room = MAX_BYTES - len(result)
            output = decoder.decompress(event.data, room + 1) if decoder else event.data
            if len(output) > room:
                raise CalendarFetchError(TOO_LARGE)
            if decoder and decoder.unused_data:
                raise CalendarFetchError(INVALID_FEED)
            result.extend(output)
        elif isinstance(event, h11.EndOfMessage):
            if decoder and not decoder.eof:
                raise CalendarFetchError(INVALID_FEED)
            return result.decode("utf-8-sig")
        else:
            raise CalendarFetchError(INVALID_FEED)


async def _response_headers(reader, protocol, deadline, remaining):
    while remaining > 0:
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        header = await reader.readuntil(b"\r\n\r\n")
        remaining -= len(header)
        if remaining < 0:
            raise CalendarFetchError(INVALID_FEED)
        protocol.receive_data(header)
        response = protocol.next_event()
        if isinstance(response, h11.Response):
            return response, remaining
        if not isinstance(response, h11.InformationalResponse) or response.status_code == 101:
            raise CalendarFetchError(UNAVAILABLE)
    raise CalendarFetchError(INVALID_FEED)


async def _request(url, tls, deadline, header_budget):
    parts = urlsplit(url)
    host = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    reader, writer = await _connect(host, tls, deadline)
    try:
        # TLS and Host identify the provider. Neither an HTTP proxy nor a second lookup is involved.
        authority = f"[{host}]" if ":" in host else host
        target = _request_target(parts, url)
        protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=_HEADER_LIMIT)
        request = h11.Request(method=b"GET", target=target.encode("ascii"), headers=[
            (b"Host", authority.encode("ascii")), (b"Accept", b"text/calendar"),
            (b"Accept-Encoding", b"gzip, deflate"), (b"Connection", b"close"),
        ])
        writer.write(protocol.send(request) + protocol.send(h11.EndOfMessage()))
        await writer.drain()

        response, header_budget = await _response_headers(reader, protocol, deadline, header_budget)
        if response.status_code in _REDIRECTS:
            location = _header(response.headers, b"location").decode("ascii")
            if not _clean_reference(location):
                raise CalendarFetchError(INVALID_LINK)
            return urljoin(url, location), None, header_budget
        if response.status_code != 200:
            raise CalendarFetchError(UNAVAILABLE)
        if _header(response.headers, b"content-range"):
            raise CalendarFetchError(INVALID_FEED)
        return None, await _body(reader, protocol, response.headers, deadline), header_budget
    finally:
        writer.close()


def _check_content(text, visited):
    stripped = text.strip()
    if not (re.match(r"BEGIN:VCALENDAR(?:\r\n|\r|\n)", stripped, re.I)
            and re.search(r"[\r\n]END:VCALENDAR\Z", stripped, re.I)):
        raise CalendarFetchError(INVALID_FEED)
    # A provider can repeat the submitted or redirected credential in a normal event field.
    # The importer unfolds continuation lines and unescapes punctuation before showing those fields.
    unfolded = re.sub(r"(?:\r\n|\n|\r)[ \t]", "", text)
    visible = unquote(re.sub(r"\\[^\r\n]", lambda match: calendar_import._unescape(match[0]), unfolded))
    for url in visited:
        parts = urlsplit(url)
        values = [url]
        if parts.query:
            values.append("?" + parts.query)
            if len(parts.query) >= 8:
                values.append(parts.query)
        if parts.path.strip("/"):
            values.append(parts.path)
        if any(unquote(value) in visible for value in values if value):
            raise CalendarFetchError(INVALID_FEED)


async def fetch_calendar(url: str) -> str:
    """Return a complete UTF-8 iCalendar document, or raise a URL-free public error."""
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS) as timer:
            deadline = timer.when()
            tls = ssl.create_default_context()
            visited = []
            header_budget = _HEADER_LIMIT  # shared by every informational response, redirect and final response
            for _ in range(MAX_REDIRECTS + 1):
                visited.append(validate_link(url))
                url, text, header_budget = await _request(url, tls, deadline, header_budget)
                if text is not None:
                    _check_content(text, visited)
                    # Buffered reads and decoding may complete without yielding to the timeout.
                    if asyncio.get_running_loop().time() >= deadline:
                        raise TimeoutError()
                    return text
            code = INVALID_LINK
    except CalendarFetchError as error:
        code = error.code
    except TimeoutError:
        code = TIMEOUT
    except (UnicodeError, zlib.error, h11.RemoteProtocolError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        code = INVALID_FEED
    except Exception:
        # Client exceptions may contain the complete URL or a secret redirect. Never chain them.
        code = UNAVAILABLE
    raise CalendarFetchError(code) from None
