"""A refusal never echoes what it refuses.

FastAPI's 422 copies each bad value back to the caller, and it runs before sign-in. So a malformed sign-in body got its password
in the answer, a large one bought a large response, and one that can't be encoded, such as a lone surrogate or a body nested
too deeply to walk, turned the refusal into a 500. Every 422 from a request's shape now comes through here, with the type, the
place and the message, which is all a screen reads, under the same bounds as core/request_numbers. A message that quotes the
value, as date.fromisoformat's does for a validator that doesn't catch it, gives way to a plain one.
"""
from __future__ import annotations

from itertools import islice
from typing import Any, Dict, Iterable, List

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from core.request_numbers import DEEPEST, NAMED, plain_key

LONGEST_MESSAGE = 300
SHORTEST_QUOTE = 4  # anything shorter turns up in ordinary words
PLAIN_MESSAGE = "Review this value."


def _place(part: Any) -> Any:
    return part if isinstance(part, int) else plain_key(str(part))


def _message(error: Dict[str, Any]) -> str:
    text, value = str(error["msg"]), error.get("input")
    if isinstance(value, str) and len(value) >= SHORTEST_QUOTE and value.casefold() in text.casefold():
        return PLAIN_MESSAGE
    return text[:LONGEST_MESSAGE].encode("utf-8", "replace").decode("utf-8")


def detail(errors: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"type": error["type"], "loc": [_place(part) for part in error["loc"][:DEEPEST + 1]], "msg": _message(error)}
            for error in islice(errors, NAMED)]


async def _refused(_request: Request, error: RequestValidationError) -> JSONResponse:
    return JSONResponse({"detail": detail(error.errors())}, status_code=422)


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _refused)
