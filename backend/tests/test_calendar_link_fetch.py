"""Private calendar transport tests use in-memory HTTPS peers, DNS answers and synthetic feeds."""
import asyncio
from concurrent.futures import Future
import gzip
import logging
import socket
import ssl
from threading import BoundedSemaphore
import traceback
from unittest.mock import AsyncMock, Mock

import pytest

from core import calendar_link_fetch as fetch


HOST = "feeds.example"
LINK = "https://feeds.example/private/test-token.ics?secret=synthetic"
PUBLIC = "93.184.216.34"
TEXT = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
REDIRECT = "https://other.example/moved/test-only.ics?key=second"


@pytest.fixture(autouse=True)
def capture_debug_logs(caplog):
    caplog.set_level(logging.DEBUG)


def reply(body=b"", status="200 OK", **headers):
    fields = {"Content-Length": str(len(body)), **headers}
    return (f"HTTP/1.1 {status}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n").encode() + body


class Transport:
    def __init__(self, monkeypatch, replies, answers=None):
        self.replies = list(replies)
        self.answers = answers or {}
        self.requests = []
        self.hosts = []
        self.lookups = []
        self.closed = []

        def resolve(host, port, *args, **kwargs):
            host = host.rstrip(".")
            self.lookups.append(host)
            return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                     (ip, port, 0, 0) if ":" in ip else (ip, port))
                    for ip in self.answers.get(host, [PUBLIC])]

        async def connect(host, port, **kwargs):
            assert port == 443
            assert host in [PUBLIC, "2606:4700:4700::1111"]
            assert kwargs["ssl"].verify_mode == ssl.CERT_REQUIRED and kwargs["ssl"].check_hostname
            assert kwargs["flags"] & socket.AI_NUMERICHOST
            self.hosts.append((host, kwargs["server_hostname"]))
            response = self.replies.pop(0)
            if isinstance(response, Exception):
                raise response
            reader = asyncio.StreamReader()
            if response is not None:
                reader.feed_data(response)
                reader.feed_eof()
            writer = Mock()
            writer.write.side_effect = self.requests.append
            writer.drain = AsyncMock()
            writer.close.side_effect = lambda: self.closed.append(True)
            return reader, writer

        monkeypatch.setattr(fetch, "getaddrinfo", resolve)
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo",
                            AsyncMock(side_effect=AssertionError("Unexpected shared resolver")))
        monkeypatch.setattr(asyncio, "open_connection", connect)


def check_error(exc, code, caplog):
    assert exc.code == code and str(exc) == code
    assert exc.__cause__ is None and exc.__context__ is None
    output = "".join(traceback.format_exception(exc)) + caplog.text
    for value in (LINK, "/private/test-token.ics", REDIRECT, "/moved/test-only.ics", "secret=synthetic", "key=second"):
        assert value not in output


@pytest.mark.parametrize("value", [
    "http://feeds.example/feed", "https://feeds.example:8443/feed", "https://person@feeds.example/feed",
    "https://feeds.example/#fragment", "https://[::1]junk/feed", "https://feeds.example/line\nbreak",
    "https://127.0.0.1/feed", "https://[::ffff:8.8.8.8]/feed", "https://[fe80::1%25en0]/feed",
])
def test_validate_rejects_invalid_links_without_network(value):
    with pytest.raises(fetch.CalendarFetchError) as caught:
        fetch.validate_link(value)
    assert caught.value.code == "invalid_link"


def test_validate_preserves_link_and_ordered_signed_query_without_network():
    url = "https://feeds.example:443/a%2Fb.ics?b=1&a=%2F&a=2"
    assert fetch.validate_link(url) == url


def test_direct_pins_address_and_verifies_hostname_without_sending_credentials(monkeypatch, caplog):
    async def run():
        transport = Transport(monkeypatch, [reply(TEXT.encode())])
        assert await fetch.fetch_calendar(LINK) == TEXT
        assert transport.lookups == [HOST] and transport.hosts == [(PUBLIC, HOST)]
        request = b"".join(transport.requests).lower()
        assert b"get /private/test-token.ics?secret=synthetic http/1.1" in request
        assert b"host: feeds.example" in request
        assert all(key not in request for key in [b"authorization:", b"cookie:", b"referer:"])
        assert transport.closed == [True]
        assert LINK not in caplog.text and "/private/test-token.ics" not in caplog.text
    asyncio.run(run())


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.0.0.1", "169.254.169.254", "100.100.100.200", "224.0.0.1", "240.0.0.1",
    "168.63.129.16", "::1", "fd00:ec2::254", "fe80::1", "ff02::1", "::ffff:8.8.8.8", "64:ff9b::1",
])
def test_refuses_entire_dns_answer_when_any_address_is_nonpublic(monkeypatch, ip, caplog):
    async def run():
        transport = Transport(monkeypatch, [], {HOST: [PUBLIC, ip]})
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "invalid_link", caplog)
        assert not transport.hosts
    asyncio.run(run())


def test_checks_redirect_before_connecting_and_keeps_location_private(monkeypatch, caplog):
    async def run():
        transport = Transport(monkeypatch, [reply(status="302 Found", Location=REDIRECT)],
                              {"other.example": ["10.0.0.4"]})
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "invalid_link", caplog)
        assert transport.hosts == [(PUBLIC, HOST)]
        assert transport.lookups == [HOST, "other.example"]
    asyncio.run(run())


def test_checked_relative_and_external_redirects_preserve_tls_and_ignore_cookies(monkeypatch):
    async def run():
        transport = Transport(monkeypatch, [
            reply(status="301 Moved", Location="/first/relative", **{"Set-Cookie": "test=one"}),
            reply(status="307 Moved", Location=REDIRECT),
            reply(status="308 Moved", Location="/last/feed"),
            reply(TEXT.encode()),
        ], {"other.example": ["2606:4700:4700::1111"]})
        assert await fetch.fetch_calendar(LINK) == TEXT
        assert transport.lookups == [HOST, HOST, "other.example", "other.example"]
        assert transport.hosts[-1] == ("2606:4700:4700::1111", "other.example")
        requests = b"".join(transport.requests).lower()
        assert b"get /first/relative http/1.1" in requests and b"get /last/feed http/1.1" in requests
        assert b"cookie:" not in requests and b"referer:" not in requests
        assert len(transport.closed) == 4
    asyncio.run(run())


def test_fourth_redirect_is_refused(monkeypatch, caplog):
    async def run():
        transport = Transport(monkeypatch, [reply(status="302 Moved", Location=REDIRECT)] * 4)
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "invalid_link", caplog)
        assert len(transport.hosts) == 4
    asyncio.run(run())


def test_tls_errors_never_chain_or_leak(monkeypatch, caplog):
    async def run():
        Transport(monkeypatch, [ssl.SSLError(LINK)])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "unavailable", caplog)
    asyncio.run(run())


def test_one_deadline_includes_redirects_and_a_stalled_body(monkeypatch, caplog):
    async def run():
        transport = Transport(monkeypatch, [reply(status="302 Moved", Location=REDIRECT), None])
        original = asyncio.timeout
        deadlines, timers = [], []

        def timeout(seconds):
            deadlines.append(seconds)
            timers.append(original(seconds))
            return timers[-1]

        async def expire_at_second_peer():
            while len(transport.hosts) < 2:
                await asyncio.sleep(0)
            timers[0].reschedule(asyncio.get_running_loop().time())

        monkeypatch.setattr(asyncio, "timeout", timeout)
        expiry = asyncio.create_task(expire_at_second_peer())
        try:
            with pytest.raises(fetch.CalendarFetchError) as caught:
                await fetch.fetch_calendar(LINK)
            check_error(caught.value, "timeout", caplog)
            assert deadlines == [fetch.TIMEOUT_SECONDS] and len(transport.closed) == 2
        finally:
            expiry.cancel()
    asyncio.run(run())


def test_gzip_calendar_within_both_limits(monkeypatch):
    async def run():
        Transport(monkeypatch, [reply(gzip.compress(TEXT.encode()), **{"Content-Encoding": "gzip"})])
        assert await fetch.fetch_calendar(LINK) == TEXT
    asyncio.run(run())


@pytest.mark.parametrize("side", ["decoded", "received"])
def test_small_fixture_stops_at_each_independent_byte_limit(monkeypatch, side, caplog):
    async def run():
        if side == "decoded":
            body = gzip.compress(("BEGIN:VCALENDAR\r\nX-NOTE:"+"a"*140+"\r\nEND:VCALENDAR\r\n").encode())
            limit = 100
            assert len(body) < limit
        else:
            body = gzip.compress(TEXT.encode())
            limit = len(body) - 1
            assert len(TEXT.encode()) <= limit
        monkeypatch.setattr(fetch, "MAX_BYTES", limit)
        Transport(monkeypatch, [reply(body, **{"Content-Encoding": "gzip"})])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "too_large", caplog)
    asyncio.run(run())


@pytest.mark.parametrize("data", [
    pytest.param(reply(TEXT.encode(), status="206 Partial Content"), id="partial-http-status"),
    pytest.param(reply(TEXT.encode(), **{"Content-Range": "bytes 0-43/100"}), id="content-range"),
    pytest.param(reply(b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"), id="missing-calendar-end"),
    pytest.param(reply(TEXT.encode(), **{"Content-Length": "1000"}), id="short-response-body"),
    pytest.param(reply(gzip.compress(TEXT.encode(), mtime=0)[:-3], **{"Content-Encoding": "gzip"}), id="truncated-gzip"),
    pytest.param(reply(TEXT.encode(), **{"Content-Encoding": "unknown"}), id="unsupported-encoding"),
])
def test_rejects_partial_or_unsupported_feeds(monkeypatch, data):
    async def run():
        Transport(monkeypatch, [data])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        assert caught.value.code in {"unavailable", "invalid_feed"}
    asyncio.run(run())


@pytest.mark.parametrize("echo", [
    LINK, "/private/test-token.ics", "/moved/test-only.ics?key=second", "key=second",
    "/private/test-\r\n token.ics", r"\/private\/test-token.ics",
])
def test_refuses_credentials_echoed_as_calendar_fields_including_before_redirect(monkeypatch, echo, caplog):
    async def run():
        content = TEXT.replace("VERSION:2.0", "VERSION:2.0\r\nSUMMARY:" + echo)
        Transport(monkeypatch, [reply(status="302 Moved", Location=REDIRECT), reply(content.encode())])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "invalid_feed", caplog)
    asyncio.run(run())



def test_received_bytes_without_declared_length_are_bounded(monkeypatch, caplog):
    async def run():
        body = gzip.compress(TEXT.encode())
        monkeypatch.setattr(fetch, "MAX_BYTES", len(body) - 1)
        assert len(TEXT.encode()) < len(body)
        Transport(monkeypatch, [b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nConnection: close\r\n\r\n" + body])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "too_large", caplog)
    asyncio.run(run())


def test_exact_limit_and_root_path_do_not_reject_an_ordinary_calendar(monkeypatch):
    async def run():
        monkeypatch.setattr(fetch, "MAX_BYTES", len(TEXT.encode()))
        Transport(monkeypatch, [reply(TEXT.encode())])
        assert await fetch.fetch_calendar("https://feeds.example/?v=2") == TEXT
    asyncio.run(run())


def test_decoder_is_given_a_bounded_output_budget_on_every_chunk(monkeypatch):
    async def run():
        actual_decoder = fetch.zlib.decompressobj
        limits = []
        class CountingDecoder:
            def __init__(self, mode):
                self.decoder = actual_decoder(mode)
            def decompress(self, data, max_length=0):
                limits.append(max_length)
                assert 0 < max_length <= fetch.MAX_BYTES + 1
                return self.decoder.decompress(data, max_length)
            def __getattr__(self, key):
                return getattr(self.decoder, key)
        monkeypatch.setattr(fetch.zlib, "decompressobj", CountingDecoder)
        Transport(monkeypatch, [reply(gzip.compress(TEXT.encode()), **{"Content-Encoding":"gzip"})])
        assert await fetch.fetch_calendar(LINK) == TEXT and limits
    asyncio.run(run())


def test_declared_oversize_is_refused_before_reading_the_feed(monkeypatch, caplog):
    async def run():
        Transport(monkeypatch, [reply(b"", **{"Content-Length":str(fetch.MAX_BYTES + 1)})])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "too_large", caplog)
    asyncio.run(run())


def test_tries_next_validated_peer_if_the_first_is_unreachable(monkeypatch):
    async def run():
        peer = "2606:4700:4700::1111"
        transport = Transport(monkeypatch, [OSError("network unavailable"), reply(TEXT.encode())],
                              {HOST: [peer, PUBLIC]})
        assert await fetch.fetch_calendar(LINK) == TEXT
        assert transport.lookups == [HOST] and transport.hosts == [(peer, HOST), (PUBLIC, HOST)]
        assert b"".join(transport.requests).count(b"GET ") == 1
    asyncio.run(run())


def test_private_link_length_preserves_exactly_8192_signed_bytes_and_refuses_the_next():
    prefix = "https://feeds.example/f?Sig=%2F%2b&A=1&A=2&pad="
    limit = 8192
    signed = prefix + "x" * (limit - len(prefix))
    assert len(signed.encode()) == limit
    assert fetch.validate_link(signed) == signed
    with pytest.raises(fetch.CalendarFetchError) as caught:
        fetch.validate_link(signed + "x")
    assert caught.value.code == "invalid_link"


@pytest.mark.parametrize("count", [2100, 4100])
def test_private_link_bounds_encoded_request_target_and_stored_utf8(count):
    url = "https://feeds.example/" + "é" * count
    assert len(url) < 8192
    with pytest.raises(fetch.CalendarFetchError) as caught:
        fetch.validate_link(url)
    assert caught.value.code == "invalid_link"


def test_oversize_redirect_is_refused_without_looking_up_another_peer(monkeypatch, caplog):
    async def run():
        # Each reference fits alone. Resolving this relative reference appends it to the first path.
        original = "https://feeds.example/" + "a" * 4000 + "/feed.ics"
        relative = "b" * 4500
        transport = Transport(monkeypatch, [reply(status="302 Found", Location=relative)])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(original)
        check_error(caught.value, "invalid_link", caplog)
        assert transport.lookups == [HOST] and len(transport.hosts) == 1
    asyncio.run(run())


def test_oversize_raw_redirect_is_refused_even_if_it_would_resolve_to_a_short_path(monkeypatch, caplog):
    async def run():
        relative = "discard/../" * 820 + "ok.ics"
        transport = Transport(monkeypatch, [reply(status="302 Found", Location=relative)])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "invalid_link", caplog)
        assert transport.lookups == [HOST] and len(transport.hosts) == 1
    asyncio.run(run())


@pytest.mark.parametrize("unknown", [LINK, [LINK], RuntimeError(LINK)])
def test_unknown_error_codes_use_only_the_fixed_unavailable_code(unknown):
    error = fetch.CalendarFetchError(unknown)
    assert error.code == "unavailable" and error.args == ("unavailable",)
    assert LINK not in repr(error) and LINK not in str(error)



def test_utf8_limit_includes_the_hostname_even_when_the_request_target_fits():
    host = ".".join(["é" * 20] * 4)
    link = "https://" + host + "/" + "x" * 8100
    assert len(link) <= 8192 < len(link.encode())
    with pytest.raises(fetch.CalendarFetchError) as caught:
        fetch.validate_link(link)
    assert caught.value.code == "invalid_link"


def test_calendar_dns_is_independent_of_the_event_loops_default_pool(monkeypatch):
    async def run():
        transport = Transport(monkeypatch, [reply(TEXT.encode())])
        loop = asyncio.get_running_loop()
        run_in_executor = loop.run_in_executor

        def dedicated_only(executor, function, *args):
            assert executor is not None, "calendar lookup attempted to use the shared pool"
            return run_in_executor(executor, function, *args)

        monkeypatch.setattr(loop, "run_in_executor", dedicated_only)
        assert await fetch.fetch_calendar(LINK) == TEXT
        assert transport.lookups == [HOST] and transport.hosts == [(PUBLIC, HOST)]
    asyncio.run(run())


@pytest.mark.parametrize("late_error", [False, True])
def test_timed_out_dns_holds_its_slot_until_the_worker_finishes(monkeypatch, caplog, late_error):
    async def run():
        transport = Transport(monkeypatch, [reply(TEXT.encode())])
        pending = Future()
        assert pending.set_running_or_notify_cancel()
        done = Future()
        answers = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (PUBLIC, 443))]
        done.set_result(answers)
        executor = Mock()
        executor.submit.side_effect = [pending, done]
        monkeypatch.setattr(fetch, "_DNS_POOL", executor, raising=False)
        monkeypatch.setattr(fetch, "_DNS_SLOTS", BoundedSemaphore(1), raising=False)
        real_timeout = asyncio.timeout
        timers = []

        def timeout(seconds):
            timers.append(real_timeout(seconds))
            return timers[-1]

        monkeypatch.setattr(asyncio, "timeout", timeout)
        first = asyncio.create_task(fetch.fetch_calendar(LINK))
        try:
            await asyncio.sleep(0)
            assert executor.submit.call_count == 1
            timers[0].reschedule(asyncio.get_running_loop().time())
            with pytest.raises(fetch.CalendarFetchError) as caught:
                await first
            check_error(caught.value, "timeout", caplog)
            with pytest.raises(fetch.CalendarFetchError) as caught:
                await fetch.fetch_calendar(LINK)
            check_error(caught.value, "unavailable", caplog)
            assert executor.submit.call_count == 1 and not transport.hosts
        finally:
            # The fake worker is independent of its cancelled awaiter.
            if late_error:
                pending.set_exception(socket.gaierror("synthetic lookup failed"))
            else:
                pending.set_result(answers)
            if not first.done():
                first.cancel()
            await asyncio.gather(first, return_exceptions=True)

        assert await fetch.fetch_calendar(LINK) == TEXT
        assert executor.submit.call_count == 2 and transport.hosts == [(PUBLIC, HOST)]
    asyncio.run(run())


def test_dns_submission_failure_releases_capacity_and_keeps_its_error_private(monkeypatch, caplog):
    async def run():
        Transport(monkeypatch, [reply(TEXT.encode())])
        done = Future()
        done.set_result([(socket.AF_INET, socket.SOCK_STREAM, 0, "", (PUBLIC, 443))])
        executor = Mock()
        executor.submit.side_effect = [RuntimeError(LINK), done]
        monkeypatch.setattr(fetch, "_DNS_POOL", executor, raising=False)
        monkeypatch.setattr(fetch, "_DNS_SLOTS", BoundedSemaphore(1), raising=False)
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "unavailable", caplog)
        assert await fetch.fetch_calendar(LINK) == TEXT
    asyncio.run(run())


CONTINUE = b"HTTP/1.1 100 Continue\r\n\r\n"
HINTS = b"HTTP/1.1 103 Early Hints\r\nLink: </calendar.css>; rel=preload\r\n\r\n"


def test_interim_headers_are_ignored_until_the_final_feed(monkeypatch):
    async def run():
        final = reply(TEXT.encode())
        total = len(CONTINUE + HINTS + final) - len(TEXT.encode())
        monkeypatch.setattr(fetch, "_HEADER_LIMIT", total)
        transport = Transport(monkeypatch, [CONTINUE + HINTS + final])
        assert await fetch.fetch_calendar(LINK) == TEXT
        assert transport.closed == [True] and len(transport.hosts) == 1
    asyncio.run(run())


def test_header_budget_includes_interim_final_and_redirect_headers(monkeypatch, caplog):
    async def run():
        redirect = reply(status="302 Found", Location=REDIRECT)
        final = reply(TEXT.encode())
        total = len(HINTS + redirect + HINTS + final) - len(TEXT.encode())
        monkeypatch.setattr(fetch, "_HEADER_LIMIT", total - 1)
        transport = Transport(monkeypatch, [HINTS + redirect, HINTS + final])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        check_error(caught.value, "invalid_feed", caplog)
        assert len(transport.closed) == 2
    asyncio.run(run())


def test_switching_protocols_cannot_produce_a_calendar(monkeypatch):
    async def run():
        upgrade = b"HTTP/1.1 101 Switching Protocols\r\nConnection: upgrade\r\nUpgrade: test\r\n\r\n"
        transport = Transport(monkeypatch, [upgrade + reply(TEXT.encode())])
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch.fetch_calendar(LINK)
        assert caught.value.code in {"unavailable", "invalid_feed"} and transport.closed == [True]
    asyncio.run(run())


def test_protocol_upgrade_event_is_refused_even_if_a_parser_returns_it():
    async def run():
        reader = Mock()
        reader.readuntil = AsyncMock(return_value=b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
        protocol = Mock()
        protocol.next_event.side_effect = [
            fetch.h11.InformationalResponse(status_code=101, headers=[]),
            fetch.h11.Response(status_code=200, headers=[]),
        ]
        with pytest.raises(fetch.CalendarFetchError) as caught:
            await fetch._response_headers(reader, protocol, asyncio.get_running_loop().time() + 10, 1024)
        assert caught.value.code == "unavailable" and reader.readuntil.await_count == 1
    asyncio.run(run())


def test_elapsed_deadline_stops_before_reading_another_buffered_header(monkeypatch):
    async def run():
        reader = Mock()
        reader.readuntil = AsyncMock(return_value=HINTS)
        protocol = Mock()
        protocol.next_event.side_effect = [
            fetch.h11.InformationalResponse(status_code=103, headers=[]),
            fetch.h11.Response(status_code=200, headers=[]),
        ]
        loop = asyncio.get_running_loop()
        # Advance the synthetic clock as soon as the first header block reaches the parser.
        with monkeypatch.context() as clock:
            clock.setattr(loop, "time", lambda: 11 if protocol.receive_data.called else 9)
            with pytest.raises(TimeoutError):
                await fetch._response_headers(reader, protocol, 10, 1024)
        assert reader.readuntil.await_count == 1
    asyncio.run(run())
