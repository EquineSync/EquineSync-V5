"""A key for each admin action a suite sends (core/admin_action_claims.py).

A route behind the durable action runner refuses a write without an ``Idempotency-Key``
(428). A suite that tests what the route does, not how a retry is answered, wraps its
client: every PUT, POST and PATCH that names no key gets a new one, so two calls stay two
actions. A call that names its own key keeps it.
"""
from __future__ import annotations

import uuid
from typing import Any

HEADER = "Idempotency-Key"


class AutoKeyed:
    def __init__(self, inner: Any):
        self._inner = inner

    def __getattr__(self, name: str):
        send = getattr(self._inner, name)
        if name not in ("post", "put", "patch"):
            return send

        def call(url, *args, headers=None, **kwargs):
            named = dict(headers or {})
            if HEADER.lower() not in {h.lower() for h in named}:
                named[HEADER] = "auto-" + uuid.uuid4().hex
            return send(url, *args, headers=named, **kwargs)
        return call


def auto_keyed(client: Any) -> AutoKeyed:
    return AutoKeyed(client)
