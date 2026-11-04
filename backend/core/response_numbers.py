"""A response never fails on a number JSON can't carry.

Python's float holds inf and nan and MongoDB stores them, but JSON has no way to write them, so one stored value used to
fail every list holding it: one horse's height_hands took down GET /api/horses for the whole barn. Every JSON response here
goes through Starlette's JSONResponse, the default and the direct calls alike, so render is the one place to catch it.

Ordinary responses aren't walked: the normal encode runs first, and only the out-of-range error falls back. The number
reads as null, so a money field reads as blank rather than as a price, and one warning names the route, never a value, so
the row can be found. Any other encoding failure, such as a circular reference, still fails as it did.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from starlette.responses import JSONResponse

from core.logging_config import request_method_var, request_path_var

logger = logging.getLogger("equinesync.response_numbers")

OUT_OF_RANGE = "Out of range float values"
_encode = JSONResponse.render


def _readable(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _readable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_readable(item) for item in value]
    return value


def render(self: JSONResponse, content: Any) -> bytes:
    try:
        return _encode(self, content)
    except ValueError as error:
        if OUT_OF_RANGE not in str(error):
            raise
    logger.warning("a response held a number JSON can't carry; it was sent as null",
                   extra={"method": request_method_var.get(), "path": request_path_var.get()})
    return _encode(self, _readable(content))


def install() -> None:
    JSONResponse.render = render
