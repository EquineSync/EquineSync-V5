"""What people write never reaches Sentry, from any route (privacy page: "not the content of your records").

The app's own Sentry configuration and the pinned SDK, with a transport that keeps what would have been sent. The
routes below are on no list in core/monitoring.py. Every value a person could have typed ends in MARK, and MARK must
be nowhere in any envelope. No MongoDB: the SDK's database listener is called with pymongo's own events.
"""
from __future__ import annotations

import ast
import http.client
import http.server
import json
import logging
import threading
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import sentry_sdk
from fastapi import FastAPI, Form
from fastapi.testclient import TestClient
from pydantic import BaseModel
from pymongo.monitoring import CommandStartedEvent, CommandSucceededEvent
from sentry_sdk.integrations.pymongo import CommandTracer
from sentry_sdk.transport import Transport

from core import monitoring
from core.middleware import RequestContextMiddleware

MARK = "zq7marker"
HORSE = "hrs_0123456789abcdef"
log = logging.getLogger("synthetic.records")


class Capture(Transport):
    """Keeps each whole envelope, headers included, and each item's payload."""

    def __init__(self, options=None):
        super().__init__(options)
        self.sent, self.items = [], []

    def capture_envelope(self, envelope):
        self.sent.append(envelope.serialize().decode("utf-8", "replace"))
        self.items += [(item.headers.get("type"), item.payload.json) for item in envelope.items]

    def of(self, kind):
        return [payload for found, payload in self.items if found == kind]


class NoteIn(BaseModel):
    note: str


class _Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def _database_call(command, number):
    """One command as the driver reports it, with its name first."""
    tracer, name = CommandTracer(), next(iter(command))
    where = ("db.internal.example", 27017)
    tracer.started(CommandStartedEvent(dict(command), "equinesync", number, where, number))
    tracer.succeeded(CommandSucceededEvent(timedelta(0), {"ok": 1}, name, number, where, number))


def _work(port):
    """A database read whose values the SDK's own stripping leaves in, and two outgoing calls."""
    _database_call({"aggregate": "horses", "pipeline": [
        {"$lookup": {"from": "notes", "pipeline": [{"$match": {"title": f"Vet {MARK}"}}], "as": "n"}}]}, 1)
    _database_call({"getMore": 77, "collection": "horses"}, 2)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200))) as client:
        client.get(f"https://api.stripe.com/v1/customers/cus_1?email={MARK}")
        client.get(f"https://files.example/barn_1/{MARK}-coggins.pdf?sig={MARK}")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", f"/bucket/{MARK}-xray.pdf?sig={MARK}")
    connection.getresponse().read()
    connection.close()


def _send_new_fields():
    """What a later SDK, or a line someone adds, could send: a field on no list, everywhere a list is kept."""
    sentry_sdk.set_context("unnamed_context", {"unnamed_field": MARK})
    sentry_sdk.set_extra("unnamed_extra", MARK)
    sentry_sdk.add_breadcrumb(category="unnamed", message=MARK, data={"unnamed_field": MARK, "status_code": 200})
    with sentry_sdk.start_span(op="http.client", name=MARK) as span:
        span.set_data("unnamed_field", MARK)
        span.set_data("http.method", "GET")
    with sentry_sdk.start_span(op="unnamed.kind", name=MARK) as span:
        span.set_tag("unnamed_tag", MARK)
    sentry_sdk.get_current_span().set_data("unnamed_field", MARK)


def _app(port):
    app = FastAPI()

    @app.post("/api/horses/{horse_id}/notes/{slug}")
    def add_note(horse_id: str, slug: str, body: NoteIn, q: str = ""):
        held = f"held {body.note}"               # a frame variable with the note in it
        _work(port)
        log.warning("note saved for %s", f"Comet {MARK}", extra={"who": MARK})
        log.error("could not file %s", f"Comet {MARK}", extra={"who": MARK})
        log.error(f"finished text {MARK}")
        try:
            raise KeyError(f"inner {MARK}")
        except KeyError as exc:
            raise ValueError(f"outer {held}") from exc

    @app.post("/api/horses/{horse_id}/form")
    def add_form(horse_id: str, note: str = Form()):
        raise RuntimeError(f"form {note}")

    @app.get("/api/horses/{horse_id}/unnamed")
    def unnamed(horse_id: str):
        _send_new_fields()
        raise RuntimeError("stop")

    @app.get("/api/horses/{horse_id}/plain")
    def plain(horse_id: str):
        _work(port)
        sentry_sdk.logger.warning("reading {what}", what=f"Comet {MARK}", attributes={"who": MARK})
        sentry_sdk.logger.warning(f"finished {MARK}")
        return {"note": MARK}

    app.add_middleware(RequestContextMiddleware)
    return app


@pytest.fixture
def sentry(monkeypatch):
    capture, real_init = Capture(), sentry_sdk.init
    previous = sentry_sdk.get_global_scope().client
    monkeypatch.setattr(sentry_sdk, "init", lambda *a, **kw: real_init(*a, **kw, transport=capture))
    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.invalid/1")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert monitoring.init_sentry()          # before the routes are built, as at server start
        capture.client = TestClient(_app(server.server_port), raise_server_exceptions=False)
        yield capture
    finally:
        server.shutdown()
        server.server_close()
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(previous)


HEADERS = {"Referer": f"https://app.example/horses?q={MARK}", "X-Note-Title": MARK, "Cookie": f"a={MARK}",
           "X-Request-ID": "req-synthetic-1", "sentry-trace": f"{'a' * 32}-{'b' * 16}-1",
           "baggage": f"sentry-trace_id={'a' * 32},sentry-sampled=true,sentry-transaction={MARK},sentry-release={MARK},"
                      f"sentry-sample_rate={MARK},sentry-public_key={MARK},sentry-new={MARK}"}


def _note(sentry):
    answer = sentry.client.post(f"/api/horses/{HORSE}/notes/{MARK}?q={MARK}", json={"note": MARK}, headers=HEADERS)
    assert answer.status_code == 500
    sentry_sdk.flush()


def _raised(sentry, name):
    return next(e for e in sentry.of("event") if (e.get("exception") or {}).get("values", [{}])[-1].get("type") == name)


def test_nothing_a_person_typed_is_in_any_envelope(sentry):
    _note(sentry)
    assert sentry.client.post(f"/api/horses/{HORSE}/form", data={"note": MARK}).status_code == 500
    assert sentry.client.get(f"/api/horses/{HORSE}/plain?q={MARK}").status_code == 200
    assert sentry.client.get(f"/api/nothing-here/{MARK}").status_code == 404
    sentry_sdk.flush()
    # Each kind was sent, or finding no marker proves nothing.
    assert len(sentry.of("event")) >= 4 and len(sentry.of("transaction")) == 4 and sentry.of("log")
    leaks = [text[max(0, text.index(MARK) - 160):text.index(MARK) + 40] for text in sentry.sent if MARK in text]
    assert leaks == []


def test_an_error_still_says_what_failed_and_where(sentry):
    _note(sentry)
    event = _raised(sentry, "ValueError")
    assert [value["type"] for value in event["exception"]["values"]] == ["KeyError", "ValueError"]
    assert not any("value" in value for value in event["exception"]["values"])
    frame = event["exception"]["values"][-1]["stacktrace"]["frames"][-1]
    assert frame["function"] == "add_note" and "raise ValueError" in frame["context_line"] and "vars" not in frame
    assert event["transaction"] == "/api/horses/{horse_id}/notes/{slug}"
    assert event["request"]["url"].endswith(f"/api/horses/{HORSE}/notes/{{slug}}")    # the id stays
    assert event["request"]["headers"]["x-note-title"] == "[Filtered]"
    assert "extra" not in event


def test_a_caller_cannot_write_into_the_envelope_header(sentry):
    """The SDK copies a caller's ``baggage`` into the header after the hooks have run. The trace itself still joins.
    It writes its own sample rate over a caller's, so ``public_key`` is the kept field that shows a value is checked."""
    _note(sentry)
    heads = [head for text in sentry.sent if (head := json.loads(text.split("\n", 1)[0]).get("trace"))]
    assert len(heads) == len(sentry.of("event")) + len(sentry.of("transaction")) == 4
    assert all(head["trace_id"] == "a" * 32 and head["sampled"] == "true" for head in heads)
    assert all(set(head) <= {"trace_id", "public_key", "sample_rate", "sample_rand", "sampled"} for head in heads)
    assert MARK not in json.dumps(heads)


def test_a_request_id_that_is_not_one_is_replaced(sentry):
    """The API writes its own id when a caller's is not shaped like one; Sentry gets that one, never the typed text."""
    sentry.client.post(f"/api/horses/{HORSE}/form", data={"note": "x"}, headers={"X-Request-ID": f"Comet's {MARK}"})
    sentry_sdk.flush()
    assert MARK not in "\n".join(sentry.sent)
    assert len(_raised(sentry, "RuntimeError")["tags"]["request_id"]) == 32


def test_every_error_carries_the_request_id_the_api_logs_under(sentry):
    _note(sentry)
    assert [event["tags"].get("request_id") for event in sentry.of("event")] == ["req-synthetic-1"] * 3


def test_a_logged_error_keeps_its_template_or_else_its_place(sentry):
    _note(sentry)
    logged = [event for event in sentry.of("event") if event.get("logger") == "synthetic.records"]
    messages = [event["logentry"] for event in logged]
    assert messages[0] == {"message": "could not file %s"}
    assert set(messages[1]) == {"message"}
    assert messages[1]["message"].startswith("synthetic.records at test_sentry_no_record_content.py:")
    assert {event["level"] for event in logged} == {"error"}
    crumb = next(c for c in _raised(sentry, "ValueError")["breadcrumbs"]["values"]
                 if c.get("category") == "synthetic.records")
    assert "message" not in crumb and crumb["level"] == "warning"
    assert set(crumb["data"]) == {"logged_at"}
    assert crumb["data"]["logged_at"].startswith("test_sentry_no_record_content.py:")


def test_a_span_names_the_command_and_collection_or_the_host_called(sentry):
    assert sentry.client.get(f"/api/horses/{HORSE}/plain").status_code == 200
    sentry_sdk.flush()
    spans = sentry.of("transaction")[0]["spans"]
    assert [s["description"] for s in spans if s["op"] == "db"] == ["aggregate horses", "getMore"]
    assert all(set(s["data"]) <= {"db.system", "db.operation", "db.mongodb.collection", "sentry.op", "sentry.origin"}
               and "tags" not in s for s in spans if s["op"] == "db")
    called = [s["description"] for s in spans if s["op"] == "http.client"]
    assert called[:2] == ["GET https://api.stripe.com/v1/customers/cus_1", "GET https://files.example"]
    assert called[2].startswith("GET http://127.0.0.1:") and called[2].count("/") == 2


def test_the_address_of_a_request_no_route_matched_is_not_sent(sentry):
    sentry.client.get(f"/api/nothing-here/{MARK}")
    sentry_sdk.flush()
    sent = sentry.of("transaction")[0]
    assert sent["transaction"] == "/[no route]" and sent["request"]["url"].endswith("/[no route]")


def test_a_field_nobody_has_named_is_dropped_in_every_place(sentry):
    """The lists say what stays, so a field on none of them goes. Beside each one a named field is sent and kept, or
    an empty event would pass."""
    sentry.client.get(f"/api/horses/{HORSE}/unnamed", headers={"X-Unnamed-Header": MARK, "Accept": "text/plain"})
    sentry_sdk.flush()
    event, trace = _raised(sentry, "RuntimeError"), sentry.of("transaction")[0]
    everything = "\n".join(sentry.sent)
    assert MARK not in everything
    for name in ("unnamed_context", "unnamed_extra", "unnamed_field", "unnamed_tag"):
        assert name not in everything, name
    for sent in (event, trace):
        assert sent["request"]["headers"]["x-unnamed-header"] == "[Filtered]"
        assert sent["request"]["headers"]["accept"] == "text/plain" and set(sent["contexts"]) >= {"trace"}
    crumb = next(c for c in event["breadcrumbs"]["values"] if c.get("category") == "unnamed")
    assert crumb["data"] == {"status_code": 200} and "message" not in crumb
    call, other = [s for s in trace["spans"] if s["op"] in ("http.client", "unnamed.kind")]
    assert (call["description"], call["data"]["http.method"]) == ("GET", "GET") and "description" not in other


def _first_place():
    int("x" + MARK)


def _second_place():
    [].index(MARK)


def test_errors_without_their_text_still_differ_by_their_stack(sentry):
    """Sentry groups by the stack when there is one. Two errors of one type, raised in two places, must not look alike
    once their text is gone; its own grouping runs on its servers and is not tested here."""
    for number, site in enumerate((_first_place, _second_place)):
        try:
            site()
        except ValueError:
            log.exception("step failed %s", number)
    sentry_sdk.flush()
    first, second = sentry.of("event")
    stacks = [[(f.get("module"), f.get("function"), f.get("lineno"), f.get("context_line"))
               for f in event["exception"]["values"][-1]["stacktrace"]["frames"]] for event in (first, second)]
    assert first["exception"]["values"][-1]["type"] == second["exception"]["values"][-1]["type"] == "ValueError"
    assert stacks[0] != stacks[1] and all(stacks)


def test_the_hooks_hold_on_their_own_if_the_sdk_collects_everything():
    """The SDK options are one layer. With a body, variables and unknown fields already collected, none gets past."""
    event = {"request": {"url": f"https://api.example/api/x/1?q={MARK}", "data": {"n": MARK}, "query_string": MARK,
                         "cookies": {"a": MARK}, "headers": {"X-New": MARK}},
             "exception": {"values": [{"type": "E", "value": MARK, "mechanism": {"type": "t", "data": {"m": MARK}},
                                       "stacktrace": {"frames": [{"module": "core.other", "vars": {"a": MARK}}]}}]},
             "contexts": {"new_context": {"a": MARK}, "trace": {"op": "http.server", "data": {"new": MARK}}},
             "extra": {"a": MARK}, "message": MARK, "logentry": {"message": MARK, "formatted": MARK, "params": []},
             "spans": [{"op": "new.kind", "description": MARK, "data": {"new": MARK}, "tags": {"t": MARK}}],
             "breadcrumbs": {"values": [{"message": MARK, "data": {"new": MARK}}]}}
    for hook in (monitoring._before_send, monitoring._before_send_transaction):
        out = hook(json.loads(json.dumps(event)), {})
        assert MARK not in json.dumps(out), hook.__name__
        assert out["exception"]["values"][0]["type"] == "E" and out["contexts"]["trace"]["op"] == "http.server"


def test_the_masks_under_the_rule_still_work_on_their_own():
    """Share-link tokens and reset-link proofs were masked before the text around them was dropped. The masks remain,
    so each is held to its job on text the rule above would not remove."""
    share, proof = f"/api/shared-horse-document/{MARK}", f"https://app.example/reset-password?token={MARK}"
    crumb = {"message": f"read {share}", "data": {"path": share, "link": proof}}
    monitoring._mask_crumb(crumb)
    assert crumb == {"message": "read /api/shared-horse-document/[token]",
                     "data": {"path": "/api/shared-horse-document/[token]",
                              "link": "https://app.example/reset-password?token=[Filtered]"}}
    event = {"exception": {"values": [{"value": f"refused {proof}"}]}, "logentry": {"message": f"sent {proof}"}}
    monitoring._mask_event_text(event)
    masked = "https://app.example/reset-password?token=[Filtered]"
    assert event["exception"]["values"] == [{"value": f"refused {masked}"}]
    assert event["logentry"] == {"message": f"sent {masked}"}
    sent = monitoring._before_send_log({"body": "x", "attributes": {"sentry.message.template": f"read {share}"}}, {})
    assert sent["body"] == "read /api/shared-horse-document/[token]"


def test_every_log_template_is_fixed_text():
    """A template goes to Sentry when its call has arguments, so a call must never build its template from values."""
    backend, built = Path(monitoring.__file__).resolve().parents[1], []
    levels = {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal"}
    for folder in ("core", "routes", "services", "."):
        for path in sorted((backend / folder).glob("*.py" if folder == "." else "**/*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in levels
                        and "log" in ast.unparse(node.func.value).lower() and len(node.args) > 1
                        and not isinstance(node.args[0], ast.Constant)):
                    built.append(f"{path.relative_to(backend)}:{node.lineno}")
    assert built == []
