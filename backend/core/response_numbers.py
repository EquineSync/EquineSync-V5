"""A response never fails on a number JSON can't carry.

Python's float holds inf and nan and MongoDB stores them, but JSON has no way to write them, so one stored value used to
fail every list holding it: one horse's height_hands took down GET /api/horses for the whole barn. Every JSON response here
goes through Starlette's JSONResponse, the default and the direct calls alike, so render is the one place to catch it. A
route's return annotation would send it past render instead, so routes returning a dict set response_model=None; a test
holds that.

Ordinary responses aren't walked: the normal encode runs first, and only the out-of-range error falls back. The number
reads as null, as a missing value does, so a screen shows a money field the way it shows one that was never set: blank, or
$0.00 where lib/api.js money() formats it. One warning names the route, never a value, so the row can be found. Any
other encoding failure, such as a circular reference, still fails as it did. Strict encoders of their own
(editor_commands version) aren't covered: they compare stored values, and a value that can't be written can't be
versioned.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from starlette.responses import JSONResponse

from core.logging_config import request_method_var, request_path_var

logger = logging.getLogger("equinesync.response_numbers")

OUT_OF_RANGE = "Out of range float values"
_encode = getattr(JSONResponse.render, "encode_first", JSONResponse.render)  # a reload mustn't wrap itself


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
    body = _encode(self, _readable(content))
    logger.warning("a response held a number JSON can't carry; it was sent as null",
                   extra={"method": request_method_var.get(), "path": request_path_var.get()})
    return body


render.encode_first = _encode


def install() -> None:
    JSONResponse.render = render
