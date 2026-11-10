"""A request can't carry a number JSON has no way to write.

Python's JSON parser reads Infinity and NaN, and 1e999 becomes infinity without a word, so a hand-written body could store
one through any float field, and a stored one fails every response holding it unless core/response_numbers catches it.
Bodies are parsed in one place, Starlette's Request.json, whether FastAPI reads the body or a route calls request.json()
itself, so this is the one place to refuse. It answers 422 naming the field, in the shape FastAPI's own 422 has.

Webhooks read the raw body and parse it themselves, so they never come through here: a provider's body, and the bytes a
signature is checked over, stay exactly as sent. The parse is the same as before unless such a number is found, and a body
with no escape, no $ref and few brackets isn't walked. The body is read before sign-in, so a refusal stays under a few KB however the body is built: at
most NAMED places, DEEPEST levels down, and LONGEST_KEY characters of a key, each sent as one plain byte. Past DEEPEST the
refusal names the body. A body nested past the parser's own limit reads as broken JSON, so it's an answer and not a 500. So
does a lone surrogate: nothing after the parser can encode one, so a string holding one failed a MongoDB read or write and any
response. A body is decoded strictly first, because json.loads on bytes lets a raw one through, and the escaped form is looked
for after that. A real pair reads as one character, so it isn't one. Three more shapes read the same way, because of what
MongoDB does with them: a NUL in a key can't be stored, though in a value it can; a body nested past DEEPEST_STORED can't either;
and a $ref key beside an $id comes back as a DBRef object, so one stored by a stranger at signup would fail every list holding
that row. Any $ref key is refused, since no real body has one.

A whole number MongoDB can't hold gets the number refusal too. It failed at the write as a 500, and on a Quick Add left the
receipt held, because the write comes after the claim and this comes before it. A number written with an exponent is a float, so
1e308 still passes.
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
TOO_LARGE_MESSAGE = "Input is too large"
LARGEST_STORED = 2 ** 63 - 1
NAMED = 10
DEEPEST = 8
LONGEST_KEY = 32
DEEPEST_STORED = 90  # MongoDB stops at 100 levels, and a record wraps what it was sent
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_NOT_FINITE = object()
_TOO_LARGE = object()
_REFUSALS = {_NOT_FINITE: ("finite_number", MESSAGE), _TOO_LARGE: ("int_too_large", TOO_LARGE_MESSAGE)}


def plain_key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "?", key[:LONGEST_KEY])  # a field's name is plain, and anything else can cost 6 bytes or fail to send


def _places(value: Any, where: Tuple[Any, ...] = ()) -> Iterator[Tuple[Tuple[Any, ...], Any]]:
    if value is _NOT_FINITE or value is _TOO_LARGE:
        yield where, value
    elif len(where) >= DEEPEST:
        return
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _places(item, (*where, plain_key(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _places(item, (*where, index))


def _cant_be_stored(data: Any) -> bool:
    level = [data]  # a level at a time: the parser reads far deeper than Python can recurse on 3.12, and a tuple per value costs too much
    for _ in range(DEEPEST_STORED + 1):
        below: List[Any] = []
        for value in level:
            if isinstance(value, str):
                if LONE_SURROGATE.search(value):
                    return True
            elif isinstance(value, dict):
                if "$ref" in value or any("\x00" in key or LONE_SURROGATE.search(key) for key in value):
                    return True
                below.extend(value.values())
            elif isinstance(value, list):
                below.extend(value)
        if not below:
            return False
        level = below
    return True


def parse(body: bytes) -> Any:
    found: List[Any] = []

    def constant(_text: str) -> Any:  # NaN, Infinity, -Infinity
        found.append(_NOT_FINITE)
        return _NOT_FINITE

    def number(text: str) -> Any:  # 1e999 parses to infinity, with no constant to catch it
        value = float(text)
        if math.isfinite(value):
            return value
        found.append(_NOT_FINITE)
        return _NOT_FINITE

    def whole(text: str) -> Any:
        value = int(text)
        if -LARGEST_STORED - 1 <= value <= LARGEST_STORED:
            return value
        found.append(_TOO_LARGE)
        return _TOO_LARGE

    text = body.decode(json.detect_encoding(body))
    try:
        data = json.loads(text, parse_constant=constant, parse_float=number, parse_int=whole)
    except RecursionError:
        raise json.JSONDecodeError("Nested too deeply", "", 0) from None
    if found:
        # A key sent twice can overwrite the value that was found, so there may be no place left to name.
        places = list(islice(_places(data), NAMED)) or [((), found[0])]
        raise HTTPException(422, [{"type": _REFUSALS[kind][0], "loc": ["body", *where], "msg": _REFUSALS[kind][1]} for where, kind in places])
    if ("\\u" in text or "$ref" in text or text.count("[") + text.count("{") > DEEPEST_STORED) and _cant_be_stored(data):
        raise json.JSONDecodeError("Can't be stored", "", 0)
    return data


async def _json(self: Request) -> Any:
    if not hasattr(self, "_json"):
        self._json = parse(await self.body())
    return self._json


def install() -> None:
    Request.json = _json
