"""A refusal never echoes what it refuses.

FastAPI's 422 copies each bad value back to the caller, and it runs before sign-in. So a malformed sign-in body got its password
in the answer, a large one bought a large response, and one that can't be encoded, such as a lone surrogate or a body nested
too deeply to walk, turned the refusal into a 500. Every 422 from a request's shape now comes through here, with the type, the
place and the message, which is all a screen reads, under the same bounds as core/request_numbers. A message that quotes the
value gives way to a plain one. So does date.fromisoformat's, which a validator can let through with its value altered or read
from another field, so looking for the value wouldn't find it.

A whole number MongoDB can't hold can arrive past the parser, as a string a field converts, a query value or a sum the app worked
out. They all end at the same place: bson refuses it while encoding, before anything reaches the server. So that one error is a
refusal wherever it comes from. Any other OverflowError is a real fault and stays a 500.
"""
from __future__ import annotations

import logging
from itertools import islice
from typing import Any, Dict, Iterable, List

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from core.logging_config import request_method_var, request_path_var
from core.request_numbers import DEEPEST, NAMED, TOO_LARGE_MESSAGE, plain_key

logger = logging.getLogger("equinesync.refusal_detail")

LONGEST_MESSAGE = 300
SHORTEST_QUOTE = 4  # anything shorter turns up in ordinary words
PLAIN_MESSAGE = "Review this value."
PLAIN_DATE = "Enter a valid date or time."
BSON_INT_LIMIT = "8-byte ints"
TOO_LARGE = [{"type": "int_too_large", "loc": ["request"], "msg": TOO_LARGE_MESSAGE}]


def _place(part: Any) -> Any:
    return part if isinstance(part, int) else plain_key(str(part))


def _message(error: Dict[str, Any]) -> str:
    text, value = str(error["msg"]), error.get("input")
    if "isoformat string" in text:
        return PLAIN_DATE
    if isinstance(value, str) and len(value) >= SHORTEST_QUOTE and value in text:
        return PLAIN_MESSAGE
    return text[:LONGEST_MESSAGE].encode("utf-8", "replace").decode("utf-8")


def detail(errors: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"type": error["type"], "loc": [_place(part) for part in error["loc"][:DEEPEST + 1]], "msg": _message(error)}
            for error in islice(errors, NAMED)]


async def _refused(_request: Request, error: RequestValidationError) -> JSONResponse:
    return JSONResponse({"detail": detail(error.errors())}, status_code=422)


def too_large_to_store(error: BaseException) -> bool:
    return isinstance(error, OverflowError) and BSON_INT_LIMIT in str(error)


def note_too_large() -> None:
    # It may be a sum the app worked out from stored data and not what a person sent, so it's worth seeing. Never the value.
    logger.warning("a write held a whole number MongoDB can't store; it was refused",
                   extra={"method": request_method_var.get(), "path": request_path_var.get()})


async def _too_large(_request: Request, error: OverflowError) -> JSONResponse:
    if not too_large_to_store(error):
        raise error
    note_too_large()
    return JSONResponse({"detail": TOO_LARGE}, status_code=422)


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _refused)
    app.add_exception_handler(OverflowError, _too_large)
