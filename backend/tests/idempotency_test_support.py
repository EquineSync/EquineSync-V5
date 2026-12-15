"""Callers of the canonical admin actions name each action (P01-E2, R-487-D08).

The twenty canonical D-08a routes require an ``Idempotency-Key`` header: the
caller holds the action's identity before anything happens. A suite that tests
a route's domain behaviour, not the identity protocol, sends one fresh key per
intended operation through ``auto_keyed``: every POST, PUT and PATCH that
carries no key gets a new one, so two calls remain two operations. A request
that sets its own key keeps it (retries and replays are tested that way). The
identity protocol itself, including the 428 refusal of a request without a key,
is tested in test_admin_action_claims_p01e2.py with an unwrapped client.

``keyed_requests`` is the same wrapper around the ``requests`` module for the
live suites that call a deployed API.
"""
from __future__ import annotations

import uuid
from typing import Any

HEADER = "Idempotency-Key"
_KEYED = ("post", "put", "patch")


class AutoKeyed:
    def __init__(self, inner: Any):
        self._inner = inner

    def _call(self, method: str):
        def call(url, *args, headers=None, **kwargs):
            sent = dict(headers or {})
            if not any(name.lower() == HEADER.lower() for name in sent):
                sent[HEADER] = "auto-" + uuid.uuid4().hex
            return getattr(self._inner, method)(url, *args, headers=sent, **kwargs)
        return call

    def __getattr__(self, name: str):
        if name in _KEYED:
            return self._call(name)
        return getattr(self._inner, name)


def auto_keyed(client: Any) -> AutoKeyed:
    return AutoKeyed(client)


def _requests_module():
    import requests
    return requests


class _LazyRequests(AutoKeyed):
    def __init__(self):
        super().__init__(None)

    def __getattr__(self, name: str):
        if self._inner is None:
            self._inner = _requests_module()
        return super().__getattr__(name)


keyed_requests = _LazyRequests()
