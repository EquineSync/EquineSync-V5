"""A request can't carry a number JSON has no way to write.

Python's JSON parser reads Infinity and NaN, and 1e999 becomes infinity without a word, so a hand-written body could store
one through any float field, and a stored one fails every response holding it unless core/response_numbers catches it.
Bodies are parsed in one place, Starlette's Request.json, whether FastAPI reads the body or a route calls request.json()
itself, so this is the one place to refuse. It answers 422 naming the field, in the shape FastAPI's own 422 has.

Webhooks read the raw body and parse it themselves, so they never come through here: a provider's body, and the bytes a
signature is checked over, stay exactly as sent. The parse is the same as before unless such a number is found, so an
ordinary body isn't walked. The body is read before sign-in, so a refusal stays under a few KB however the body is built: at
most NAMED places, DEEPEST levels down, and LONGEST_KEY characters of a key, each sent as one plain byte. Past DEEPEST the
refusal names the body. A body nested past the parser's own limit reads as broken JSON, so it's an answer and not a 500.
"""
from __future__ import annotations

import json
import math
import re
from itertools import islice
from typing import Any, Iterator, List, Tuple

from fastapi import HTTPException
from starlette.requests import Request

MESSAGE = "Input should be a finite number"
NAMED = 10
DEEPEST = 8
LONGEST_KEY = 32
_NOT_FINITE = object()


def _key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "?", key[:LONGEST_KEY])  # a field's name is plain, and anything else can cost 6 bytes or fail to send


def _places(value: Any, where: Tuple[Any, ...] = ()) -> Iterator[Tuple[Any, ...]]:
    if value is _NOT_FINITE:
        yield where
    elif len(where) >= DEEPEST:
        return
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _places(item, (*where, _key(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _places(item, (*where, index))


def parse(body: bytes) -> Any:
    found: List[str] = []

    def constant(_text: str) -> Any:  # NaN, Infinity, -Infinity
        found.append("constant")
        return _NOT_FINITE

    def number(text: str) -> Any:  # 1e999 parses to infinity, with no constant to catch it
        value = float(text)
        if math.isfinite(value):
            return value
        found.append("number")
        return _NOT_FINITE

    try:
        data = json.loads(body, parse_constant=constant, parse_float=number)
    except RecursionError:
        raise json.JSONDecodeError("Nested too deeply", "", 0) from None
    if found:
        # A key sent twice can overwrite the value that was found, so there may be no place left to name.
        places = list(islice(_places(data), NAMED)) or [()]
        raise HTTPException(422, [{"type": "finite_number", "loc": ["body", *where], "msg": MESSAGE, "input": None} for where in places])
    return data


async def _json(self: Request) -> Any:
    if not hasattr(self, "_json"):
        self._json = parse(await self.body())
    return self._json


def install() -> None:
    Request.json = _json
