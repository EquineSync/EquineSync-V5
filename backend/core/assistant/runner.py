"""The assistant's tool runner (FD-2026-12-18-01, step 1a).

A tool is an existing GET route on a fixed list (``core.assistant.tools``). The runner sends each call as an
in-process request through the app itself, so the person gets exactly what their screen would get:

- every middleware runs (``MIDDLEWARE``), with the wrappers and framework layers around them (``WRAPPERS``,
  ``INNER_LAYERS``), and so do ``get_current_user``, the facility guard (with the tool route's
  own method and template, ``core.tenancy``), the route's dependencies and its ``response_model``;
- the request carries only the person's own bearer token, ``X-Forwarded-For`` as received, the barn the person named
  (``X-Active-Barn``: ``core.active_barn.apply_active_barn`` sets the request's barn and role from it, and refuses a
  barn the person is not a member of) and the chat request's id (``FORWARDED``), with a fixed ``Host``: no cookie,
  ``Origin`` or other header from the chat request. Header values are copied from the chat request as received, and
  only when present; the model's arguments only fill the URL template, so nothing it supplies can set a header;
- the URL is built only from the tool's template. Each path parameter must match the tool's pattern and is encoded
  with ``quote(safe="")``; query parameters come from declared names only, and every declared one is required. The
  built path is resolved against the app's routes first, and the call is refused unless that tool's own route is the
  one that answers;
- each call runs in its own task, started from an empty context and an empty request state, as a new request to the
  server starts: nothing the chat request set (the facility guard's answer ``core.tenancy._GATE_REFUSAL``, the sends
  ``core.invite_holds`` holds for the chat's response, any privilege) reaches the tool request, and nothing it sets
  comes back. The request id arrives as the forwarded ``X-Request-ID``, which ``RequestContextMiddleware`` sets;
- a tool call has one deadline, which covers the request and the shaping of its answer; a turn has at most
  ``MAX_TOOL_CALLS_PER_TURN`` calls, a call to a tool not on the list included. Nothing redirects: a 3xx, a 5xx, a
  timeout, an error (in the request or in the shaping) or an unreadable body becomes ``COULD_NOT_READ``, with no body
  or traceback; a 4xx passes only its ``detail`` words (a text detail, or the ``message`` of a detail object), the
  ones the screen would show.

The parsed answer is then cut to the tool's declared fields and at most ``MAX_ROWS`` rows, after the young riders'
filter (``core.assistant.minors``) has taken out every row whose person fields, in the answer or in its stored record,
name someone not known to be an adult.

``check_startup`` fails closed. With ``assistant_chat`` on, ``server.py`` calls it once the app is built, and a test
calls it with the switch off, so a change that breaks a rule fails CI either way.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import quote, unquote, urlencode

from fastapi.routing import APIRoute
from starlette.routing import Match

from core.assistant import minors
from core.assistant.tools import TOOLS, Tool, stored_records

logger = logging.getLogger(__name__)

TOOL_TIMEOUT_SECONDS = 10.0
MAX_TOOL_CALLS_PER_TURN = 6
MAX_ROWS = 50
MAX_BODY_BYTES = 1_000_000
MAX_DETAIL_CHARS = 300
COULD_NOT_READ = "Couldn't read that just now."
NOT_ACCEPTED = "That request wasn't accepted."
TOOL_HOST = b"assistant-tool.internal"
FORWARDED = (b"authorization", b"x-forwarded-for", b"x-active-barn")
# No declared pattern may admit any of these (check_startup); the per-tool tests send them too.
HOSTILE_VALUES = ("/", "a/b", "..", "../x", "%2F", "a%2Fb", "?", "a?b", "#", "a#b", "\\", "a\\b", "", " ", "a b",
                  "%", "a%00", "a" * 1000)

# FD-2026-12-18-01, "Middleware": each of the app's middleware is run by the tool runner for every call, or recorded
# as not needed for that route with the reason and a test. A tool call is a request through the whole app, so every
# one runs; backend/tests/test_assistant_tool_runner.py proves each ran on a tool call. A middleware added to
# server.py without an entry here fails start-up (with the switch on) and that test (always).
MIDDLEWARE = {
    "RequestBodyLimitMiddleware": "run",
    "CORSMiddleware": "run",
    "SecurityHeadersMiddleware": "run",
    "VoiceOriginGate": "run",
    "RequestContextMiddleware": "run",
    # The context is empty, so no chat holder is there to defer to: the outer wrapper below holds the tool request's
    # own list, and this one steps aside for it, as on any request.
    "SendsAfterResponse": "run, with the tool request's own list",
    "ClientIpMiddleware": "run",
}

# The rest of the stack the app builds (app.build_middleware_stack(), outermost first), by qualified class name: the
# wrappers server.py patches in through build_middleware_stack, and the framework's own layers. A tool call is a full
# ASGI call into the app, so each runs too. check_startup compares this record, with app.user_middleware between
# them, against the stack the app actually builds, so a wrapper added there fails closed until it is recorded here.
WRAPPERS = {
    "core.invite_holds.SendsAfterResponse": (
        "runs (full ASGI call): core.invite_holds.hold_outside_error_handler wraps the built stack in it, outside "
        "Starlette's error handler; it holds the tool request's sends until its response is done"),
    "starlette.middleware.errors.ServerErrorMiddleware": "runs (full ASGI call): Starlette's error handler",
}
INNER_LAYERS = {
    "starlette.middleware.exceptions.ExceptionMiddleware": "runs (full ASGI call): Starlette's exception handlers",
    "fastapi.middleware.asyncexitstack.AsyncExitStackMiddleware": "runs (full ASGI call): FastAPI's exit stack",
}

WRITE_PARITY = ("A non-GET tool needs FD-2026-12-18-01's write parity cases first: a barn read-only for dunning, a barn "
                "whose free period ended unpaid and a horse owner exempt from read-only, each for an allowed and a "
                "refused person.")

_PLACEHOLDER = re.compile(r"{([A-Za-z_][A-Za-z0-9_]*)(?::[A-Za-z_][A-Za-z0-9_]*)?}")


class ToolInputError(ValueError):
    """An argument the tool does not declare, one that fails its pattern, or a path another route would answer."""


class ToolCallLimit(RuntimeError):
    """The chat turn has made ``MAX_TOOL_CALLS_PER_TURN`` calls already."""


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    status: int
    data: Any = None
    withheld: int = 0
    truncated: bool = False
    message: Optional[str] = None


@dataclass(frozen=True)
class _Answer:
    status: int
    headers: tuple
    body: Optional[bytes]   # None: the body ran over MAX_BODY_BYTES


# ---------------------------------------------------------------------------
# Building and resolving the URL
# ---------------------------------------------------------------------------

def build_url(tool: Tool, arguments: Mapping[str, Any]) -> tuple[str, str]:
    """The encoded path and query string for one call, from the tool's template and declared names only."""
    unknown = set(arguments) - set(tool.path_params) - set(tool.query_params)
    if unknown:
        raise ToolInputError(f"Unknown argument for {tool.name}: {sorted(unknown)}")

    def checked(name: str, pattern: str) -> str:
        value = arguments.get(name)
        if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
            raise ToolInputError(f"Invalid {name} for {tool.name}.")
        return value

    path = _PLACEHOLDER.sub(lambda m: quote(checked(m.group(1), tool.path_params[m.group(1)]), safe=""), tool.template)
    query = [(name, checked(name, pattern)) for name, pattern in tool.query_params.items()]
    return path, urlencode(query)


def mounted_route(app, tool: Tool) -> APIRoute:
    """The one GET route mounted on the app with the tool's template."""
    found = [r for r in app.router.routes
             if isinstance(r, APIRoute) and r.path_format == tool.template and "GET" in r.methods]
    if len(found) != 1:
        raise RuntimeError(f"Assistant tool {tool.name}: expected one GET {tool.template}; found {len(found)}.")
    return found[0]


def answering_route(app, path: str):
    """The route the app would answer ``GET path`` with: the first full match, as Starlette's router picks it."""
    scope = {"type": "http", "method": "GET", "path": unquote(path), "root_path": "", "headers": []}
    for route in app.router.routes:
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return route
    return None


# ---------------------------------------------------------------------------
# One call
# ---------------------------------------------------------------------------

def tool_scope(outer: Mapping[str, Any], request_id: Optional[str], path: str, query: str) -> dict:
    """The ASGI scope of one tool request: the forwarded headers only, a fixed host, an empty state."""
    headers = [(b"host", TOOL_HOST)]
    headers += [(k.lower(), v) for k, v in outer.get("headers", []) if k.lower() in FORWARDED]
    if request_id:
        headers.append((b"x-request-id", str(request_id).encode("latin-1")))
    return {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "GET", "scheme": outer.get("scheme", "http"),
        "path": unquote(path), "raw_path": path.encode("ascii"), "query_string": query.encode("ascii"),
        "root_path": "", "headers": headers,
        "client": outer.get("client"), "server": outer.get("server"), "state": {},
    }


async def _send(app, scope: dict) -> _Answer:
    """One in-process request through the whole app."""
    status: list[int] = []
    headers: list = []
    body = bytearray()
    done = asyncio.Event()
    first = True
    too_large = False

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal too_large
        if message["type"] == "http.response.start":
            status.append(message["status"])
            headers.extend(message.get("headers") or [])
        elif message["type"] == "http.response.body":
            if not too_large:
                body.extend(message.get("body", b""))
                if len(body) > MAX_BODY_BYTES:
                    too_large = True
                    body.clear()
            if not message.get("more_body", False):
                done.set()

    await app(scope, receive, send)
    return _Answer(status[0] if status else 500, tuple(headers), None if too_large else bytes(body))


def _refusal(status: int, body: bytes) -> ToolResult:
    if 400 <= status < 500:
        try:
            detail = json.loads(body).get("detail")
        except (ValueError, AttributeError):
            detail = None
        if isinstance(detail, dict):
            detail = detail.get("message")   # the shape the screens read for a coded refusal
        words = detail if isinstance(detail, str) and detail.strip() else NOT_ACCEPTED
        return ToolResult(ok=False, status=status, message=words[:MAX_DETAIL_CHARS])
    return ToolResult(ok=False, status=status, message=COULD_NOT_READ)


async def call_tool(app, db, reader: Mapping[str, Any], outer: Mapping[str, Any], tool: Tool,
                    arguments: Mapping[str, Any], *, request_id: Optional[str] = None) -> ToolResult:
    """Run one tool as the person whose chat request ``outer`` is (its ASGI scope), and shape the answer.

    ``reader`` is the person as the chat request's own ``get_current_user`` resolved them (their barn included); the
    young riders' filter reads riders in that barn."""
    path, query = build_url(tool, arguments)
    if answering_route(app, path) is not mounted_route(app, tool):
        raise ToolInputError(f"{tool.name}: the built path is not answered by its own route.")
    if request_id is None:
        from core.logging_config import request_id_var
        request_id = request_id_var.get()   # the chat request's own, read here, before the empty context
    scope = tool_scope(outer, request_id, path, query)
    # An empty context: the tool request inherits nothing. RequestContextMiddleware runs on the tool request too and
    # mints its own audit correlation id (core/logging_config.audit_correlation_var, FF-43-R004), so a tool request's
    # audit rows get an id of their own, and a value set in this context before the call would be overwritten. Step
    # 1's tools are reads that write no audit rows; whether a writing tool's rows share the chat request's id is decided
    # with the first such tool, by the server (never a header).
    context = contextvars.Context()
    try:
        async with asyncio.timeout(TOOL_TIMEOUT_SECONDS):   # one deadline: the request and the shaping of its answer
            answer = await asyncio.create_task(_send(app, scope), context=context)
            if answer.body is None:
                return ToolResult(ok=False, status=answer.status, message=COULD_NOT_READ)
            if not 200 <= answer.status < 300:
                return _refusal(answer.status, answer.body)
            try:
                data = json.loads(answer.body) if answer.body else None
            except ValueError:
                return ToolResult(ok=False, status=answer.status, message=COULD_NOT_READ)
            return await shape(db, reader, tool, answer.status, data)
    except TimeoutError:
        logger.warning("assistant tool %s timed out", tool.name)
        return ToolResult(ok=False, status=504, message=COULD_NOT_READ)
    except Exception as error:  # an error the app re-raised after its 500, or one in the shaping: no words from it
        logger.warning("assistant tool %s failed: %s", tool.name, type(error).__name__)
        return ToolResult(ok=False, status=500, message=COULD_NOT_READ)


async def _with_linked_names(db, reader, tool: Tool, rows: list) -> list:
    """The rows, each less any name in ``linked_names`` whose id its stored record does not hold. Every record stored
    under the row's id in the reader's barn must hold one."""
    if not (tool.linked_names and rows):
        return rows
    records = await stored_records(db, reader, rows, tool.stored, tool.linked_names.values())
    given = []
    for row in rows:
        row_id = row.get(tool.stored[1])
        kept_as = records.get(row_id) if isinstance(row_id, str) else None
        unlinked = {name for name, id_field in tool.linked_names.items()
                    if not kept_as or not all(_is_id(record.get(id_field)) for record in kept_as)}
        given.append({k: v for k, v in row.items() if k not in unlinked})
    return given


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


async def shape(db, reader, tool: Tool, status: int, data: Any) -> ToolResult:
    """Withhold young riders' rows, then keep the declared fields and at most ``MAX_ROWS`` rows."""
    if tool.rows is None:
        if not isinstance(data, dict):
            return ToolResult(ok=False, status=status, message=COULD_NOT_READ)
        rows = [data]
    else:
        rows = data if tool.rows == "" else (data.get(tool.rows) if isinstance(data, dict) else None)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return ToolResult(ok=False, status=status, message=COULD_NOT_READ)
    kept, withheld = await minors.withhold(db, reader, rows, tool.person_fields, tool.person_names, tool.stored)
    given = await _with_linked_names(db, reader, tool, kept[:MAX_ROWS])   # a name only when its id is stored
    if tool.rows is None:
        record = {k: given[0][k] for k in tool.fields if k in given[0]} if given else None
        return ToolResult(ok=True, status=status, data=record, withheld=withheld)
    trimmed = [{k: r[k] for k in tool.fields if k in r} for r in given]
    return ToolResult(ok=True, status=status, data=trimmed, withheld=withheld, truncated=len(kept) > MAX_ROWS)


class Turn:
    """One chat turn's tool calls, capped at ``MAX_TOOL_CALLS_PER_TURN``."""

    def __init__(self, app, db, reader, outer: Mapping[str, Any], *, request_id: Optional[str] = None,
                 tools: Sequence[Tool] = TOOLS):
        self.app, self.db, self.reader, self.outer, self.request_id = app, db, reader, outer, request_id
        self.tools = {t.name: t for t in tools}
        self.calls = 0

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolResult:
        if self.calls >= MAX_TOOL_CALLS_PER_TURN:
            raise ToolCallLimit(f"At most {MAX_TOOL_CALLS_PER_TURN} tool calls per turn.")
        self.calls += 1   # every call the model makes counts, a refused one included
        tool = self.tools.get(name)
        if tool is None:
            raise ToolInputError(f"No tool named {name!r}.")
        return await call_tool(self.app, self.db, self.reader, self.outer, tool, arguments, request_id=self.request_id)


# ---------------------------------------------------------------------------
# Start-up checks
# ---------------------------------------------------------------------------

def _middleware_names(app) -> list[str]:
    return [getattr(m.cls, "__name__", repr(m.cls)) for m in app.user_middleware]


def _qualified(cls) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def built_stack(app) -> list[str]:
    """The layers of the stack the app builds, outermost first, down to its router. A layer that does not keep the
    next one as ``.app`` cannot be read past, and fails closed; so does a stack that ends at a router other than
    ``app.router``, whose routes ``answering_route`` reads.

    ``build_middleware_stack()`` builds a spare stack: every middleware's ``__init__`` runs again and the new instances
    are dropped once read. The stack the app serves with (``app.middleware_stack``) is not touched, but a middleware
    whose ``__init__`` has effects would repeat them here."""
    from starlette.routing import Router
    layer, names = app.build_middleware_stack(), []
    while not isinstance(layer, Router):
        names.append(_qualified(type(layer)))
        layer = getattr(layer, "app", None)
        if layer is None or len(names) > 64:
            raise RuntimeError(f"Assistant: the app's built middleware stack could not be read past {names[-1]}.")
    if layer is not app.router:
        raise RuntimeError("Assistant: the app's built middleware stack ends at a router other than the app's own.")
    return names


def _route_problem(route: APIRoute, get_current_user, require_active_facility) -> Optional[str]:
    """What, if anything, makes a tool route other than a plain read by the signed-in person behind the facility guard.
    Read from the dependency graph FastAPI runs (``route.dependant``), which has the route's, the router's and the
    endpoint's own dependencies as FastAPI resolves them (an ``Annotated`` marker or a type alias included)."""
    from core.quick_add_commands import QuickAddRoute
    plain = type(route) is APIRoute or (type(route) is QuickAddRoute and not hasattr(route.endpoint, "quick_add_path"))
    if not plain:
        return f"the route class {type(route).__name__} is not a plain APIRoute"
    dependant = route.dependant
    guards = [d for d in dependant.dependencies if d.name is None]
    bindings = [d for d in dependant.dependencies if d.name is not None]
    if len(guards) != 1 or guards[0].call is not require_active_facility:
        return (f"the route must have the facility guard and nothing else as its dependencies; "
                f"found {[getattr(d.call, '__name__', d.call) for d in guards]}")
    if len(bindings) != 1 or bindings[0].name != "user" or bindings[0].call is not get_current_user:
        return (f"its one parameter dependency must be the signed-in user binding (user); found "
                f"{[(d.name, getattr(d.call, '__name__', d.call)) for d in bindings]}, not the signed-in user binding")
    if dependant.body_params:
        return f"a GET tool route takes no body ({[f.name for f in dependant.body_params]})"
    if dependant.background_tasks_param_name:
        return "a tool route queues no background task"
    if dependant.header_params or dependant.cookie_params:
        return "a tool route reads no header or cookie parameter (the tool request does not carry them)"
    return None


def check_tool(tool: Tool) -> None:
    """The rules a tool's own declaration must meet, before any route is looked at."""
    if tool.method != "GET":
        raise RuntimeError(f"Assistant tool {tool.name}: step 1 tools are GET only. {WRITE_PARITY}")
    placeholders = set(_PLACEHOLDER.findall(tool.template))
    if placeholders != set(tool.path_params):
        raise RuntimeError(f"Assistant tool {tool.name}: path patterns {sorted(tool.path_params)} "
                           f"do not match the template's {sorted(placeholders)}.")
    for pattern in list(tool.path_params.values()) + list(tool.query_params.values()):
        admitted = [h for h in HOSTILE_VALUES if re.fullmatch(pattern, h) is not None]
        if admitted:
            raise RuntimeError(f"Assistant tool {tool.name}: pattern {pattern!r} admits {admitted[0][:20]!r}.")
    if tool.person_fields is None:
        raise RuntimeError(f"Assistant tool {tool.name}: no person fields declared (declare {{}} for none).")
    for field_name, kind in tool.person_fields.items():
        if kind not in minors.PERSON_KINDS:
            raise RuntimeError(f"Assistant tool {tool.name}: person field {field_name} has kind {kind!r}.")
    for name_field, id_field in tool.person_names.items():
        if id_field not in tool.person_fields:
            raise RuntimeError(f"Assistant tool {tool.name}: name field {name_field} pairs with {id_field}, "
                               f"which is not a person field.")
    for name_field in tool.fields:
        if (name_field == "name" or name_field.endswith("_name")) and not (
                (name_field in tool.person_names) ^ (name_field in tool.other_names)):
            raise RuntimeError(f"Assistant tool {tool.name}: field {name_field} names someone or something; declare it "
                               f"once, in person_names (with its id field) or in other_names (what it names).")
    for id_field in tool.person_fields:
        name_field = id_field[:-3] + "_name" if id_field.endswith("_id") else None
        if name_field in tool.fields and tool.person_names.get(name_field) != id_field:
            raise RuntimeError(f"Assistant tool {tool.name}: field {name_field} names the person {id_field} names; "
                               f"declare the pair in person_names.")
    if tool.person_fields and tool.stored is None:
        raise RuntimeError(f"Assistant tool {tool.name}: declare where its rows are stored; an answer may leave out a "
                           f"person its record names.")
    for name_field in tool.linked_names:
        if name_field not in tool.other_names or tool.stored is None:
            raise RuntimeError(f"Assistant tool {tool.name}: linked name {name_field} must be in other_names, and the "
                               f"tool must declare where its rows are stored.")
    if not tool.fields:
        raise RuntimeError(f"Assistant tool {tool.name}: no fields declared.")


def check_startup(app, *, get_current_user, require_active_facility, tools: Optional[Iterable[Tool]] = None) -> None:
    """Fail closed on a tool, route or middleware the assistant's rules do not allow (FD-2026-12-18-01).
    ``tools`` defaults to the fixed list as it stands when called."""
    tools = TOOLS if tools is None else tools
    names = _middleware_names(app)
    unknown = [n for n in names if n not in MIDDLEWARE]
    missing = [n for n in MIDDLEWARE if n not in names]
    if unknown or missing or len(names) != len(set(names)):
        raise RuntimeError(f"Assistant middleware record does not match the app: unknown {unknown}, missing {missing}.")
    expected = [*WRAPPERS, *(_qualified(m.cls) for m in app.user_middleware), *INNER_LAYERS]
    built = built_stack(app)
    if built != expected:
        raise RuntimeError(f"Assistant: the app's built middleware stack does not match the record: built {built}, "
                           f"recorded {expected}.")
    seen = set()
    for tool in tools:
        if tool.name in seen:
            raise RuntimeError(f"Assistant tool {tool.name} is listed twice.")
        seen.add(tool.name)
        check_tool(tool)
        problem = _route_problem(mounted_route(app, tool), get_current_user, require_active_facility)
        if problem:
            raise RuntimeError(f"Assistant tool {tool.name}: {problem}.")
