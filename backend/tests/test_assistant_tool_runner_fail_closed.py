"""The assistant's tool runner fails closed on answers the screens never get (FD-2026-12-18-01, step 1a).

Four guards in core/assistant whose removal the answers in test_assistant_tool_runner.py do not show: a 5xx's detail,
a 3xx that carries a JSON body, a JSON body over the size cap, and a person field of a kind the young riders' filter
does not know. Each answer here would read as a good one if its guard were gone. None needs a database.
"""
from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from core.assistant import minors, runner, tools
from core.assistant.runner import COULD_NOT_READ, call_tool

_OUTER = {"type": "http", "scheme": "http", "client": ("203.0.113.9", 41000), "server": ("testserver", 80),
          "headers": [(b"x-forwarded-for", b"198.51.100.9")]}


def _app():
    app = FastAPI()

    @app.get("/api/f/unavailable")
    async def unavailable():
        raise HTTPException(503, "db-internal.example:27017 is not answering")

    @app.get("/api/f/moved")
    async def moved():
        return JSONResponse({"item_id": "elsewhere"}, status_code=302, headers={"location": "/api/f/elsewhere"})

    @app.get("/api/f/large")
    async def large():
        return {"item_id": "x" * 5000}
    return app


def _call(name):
    tool = tools.Tool(name=name, description="", template=f"/api/f/{name}", fields=("item_id",), person_fields={})
    return asyncio.run(call_tool(_app(), None, {}, _OUTER, tool, {}))


def test_a_5xx_answer_passes_none_of_its_detail():
    """Condition 3: a 5xx the app answers (not one it raises) says COULD_NOT_READ; only a 4xx passes its detail."""
    answer = _call("unavailable")
    assert (answer.ok, answer.status, answer.message, answer.data) == (False, 503, COULD_NOT_READ, None)


def test_a_3xx_answer_is_not_read_even_with_a_json_body():
    """Condition 3: nothing redirects, and a 3xx is not an answer, though its body would pass as one."""
    answer = _call("moved")
    assert (answer.ok, answer.status, answer.message, answer.data) == (False, 302, COULD_NOT_READ, None)


def test_a_json_body_over_the_cap_is_not_read(monkeypatch):
    """Condition 4: a body over MAX_BODY_BYTES is not read, though it is JSON of the tool's shape."""
    monkeypatch.setattr(runner, "MAX_BODY_BYTES", 1000)
    answer = _call("large")
    assert (answer.ok, answer.status, answer.message, answer.data) == (False, 200, COULD_NOT_READ, None)


def test_a_person_field_of_an_unknown_kind_withholds_every_row():
    """Condition 6: a person field of a kind the filter does not know withholds every row, a row naming no one in it
    included (check_tool refuses such a tool at start-up; the filter fails closed on its own as well)."""
    rows = [{"id": "a", "who": None}, {"id": "b", "who": ""}, {"id": "c", "who": "g1"}]
    kept, withheld = asyncio.run(minors.withhold(None, {}, rows, {"who": "guardian"}))
    assert (kept, withheld) == ([], 3)
