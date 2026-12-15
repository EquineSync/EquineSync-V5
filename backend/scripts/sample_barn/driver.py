"""How the seed talks to the app: through the app's own routes, in this
process, as the sample people themselves.

Nothing is listening on a port. The seed calls the same route functions a
browser would reach, with the same checks, so a row can only be stored in a
state the app itself produces. The app's start-up is not run: start-up is
where the app starts its background jobs (the notice dispatcher, the digests,
the nudges), and a seed run must start none of them.

A test passes its own client (the one its session already holds); the script
makes one with ``open_app``.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple


class StepFailed(RuntimeError):
    """A route refused a step of the seed. Carries the route and the app's
    answer code, never what was sent."""

    def __init__(self, method: str, path: str, status: int, code: str) -> None:
        super().__init__(f"{method} {path} answered {status}{f' ({code})' if code else ''}")
        self.method, self.path, self.status, self.code = method, path, status, code
        # The run's writes to rows it did not make, by collection, up to the stop (``run.seed`` fills it in).
        self.foreign: Dict[str, int] = {}


def _answer_code(response) -> str:
    """The short code or words of a refusal: enough to say why, and nothing
    the request carried."""
    try:
        detail = response.json().get("detail")
    except Exception:
        return ""
    if isinstance(detail, Mapping):
        detail = detail.get("code") or detail.get("message") or ""
    if isinstance(detail, list):       # a validation answer: which fields, not their values
        fields = sorted({".".join(str(part) for part in (item.get("loc") or [])[1:]) for item in detail
                         if isinstance(item, Mapping)})
        return "fields: " + ", ".join(field for field in fields if field)
    return str(detail)[:160] if detail else ""


def refused_with(response, status: int, code: str) -> bool:
    """Whether ``response`` is the app's refusal ``status`` with the answer code ``code``, read as the app gave it. A
    step tells one refusal from another by this, never by the code a ``StepFailed`` shows: the cast's private words
    are taken out of that, and a part of a name can sit inside a code."""
    return response.status_code == status and _answer_code(response) == code


class _NoStartUp:
    """The app, with its start-up and shut-down answered here instead of run."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return


@contextmanager
def open_app(app) -> Iterator[Any]:
    """A client for ``app`` that runs no start-up. One client, held open for
    the whole run, so every request shares one event loop with the database
    driver."""
    from starlette.testclient import TestClient

    with TestClient(_NoStartUp(app)) as client:
        yield client


class Session:
    """One signed-in sample person."""

    def __init__(self, client, token: str, user: Mapping[str, Any], failed=None) -> None:
        self._client = client
        self._headers = {"Authorization": f"Bearer {token}"}
        self._failed = failed or (lambda method, path, response: StepFailed(
            method, path, response.status_code, _answer_code(response)))
        self.user = dict(user)

    @property
    def user_id(self) -> str:
        return self.user["id"]

    def request(self, method: str, path: str, *, expect: tuple = (200, 201), **kwargs: Any):
        headers = {**self._headers, **(kwargs.pop("headers", None) or {})}
        response = self._client.request(method, f"/api{path}", headers=headers, **kwargs)
        if expect and response.status_code not in expect:
            raise self._failed(method, path, response)
        return response

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs).json()

    def post(self, path: str, body: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        return self.request("POST", path, json=dict(body or {}), **kwargs).json()

    def put(self, path: str, body: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        return self.request("PUT", path, json=dict(body or {}), **kwargs).json()

    def patch(self, path: str, body: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        return self.request("PATCH", path, json=dict(body or {}), **kwargs).json()


def _without(words: Tuple[str, ...], text: str) -> str:
    """``text`` with every one of ``words`` taken out, whatever its case."""
    for word in words:
        text = re.sub(re.escape(word), "…", text, flags=re.IGNORECASE)
    return text


class Driver:
    """The seed's hands on the app.

    ``private`` are words that must never reach a terminal or a log (the
    cast's names, addresses and numbers). The app's words for a refused step
    are passed on with those taken out."""

    def __init__(self, client, private: Tuple[str, ...] = ()) -> None:
        self.client = client
        self.private = tuple(sorted({word for word in private if word}, key=len, reverse=True))
        self._sessions: Dict[str, Session] = {}

    def _failed(self, method: str, path: str, response) -> StepFailed:
        return StepFailed(method, path, response.status_code, _without(self.private, _answer_code(response)))

    def refusal(self, method: str, path: str, response) -> StepFailed:
        """The step failure ``response`` makes, to be raised: its status and its code, with the private words taken
        out (``refused_with`` tells one refusal from another)."""
        return self._failed(method, path, response)

    def call(self, method: str, path: str, body: Optional[Mapping[str, Any]] = None, *,
             expect: tuple = (200, 201)) -> Any:
        """A request with no sign-in (sign-up, accepting an invitation)."""
        response = self.client.request(method, f"/api{path}", json=dict(body or {}))
        if expect and response.status_code not in expect:
            raise self._failed(method, path, response)
        return response.json()

    def sign_in(self, key: str, email: str, password: str) -> Session:
        """Sign in through the app's own sign-in route and remember the
        session under ``key``."""
        answer = self.call("POST", "/auth/login", {"email": email, "password": password})
        token = answer.get("token") or answer.get("access_token")
        if not token:
            raise StepFailed("POST", "/auth/login", 200, "no session in the answer")
        session = Session(self.client, token, answer.get("user") or {}, self._failed)
        if not session.user.get("id"):
            session.user = session.get("/auth/me")
        self._sessions[key] = session
        return session

    def hold(self, key: str, session: Session) -> Session:
        """Remember, under ``key``, a session someone else made."""
        self._sessions[key] = session
        return session

    def as_(self, key: str) -> Session:
        return self._sessions[key]

    def signed_in(self, key: str) -> bool:
        return key in self._sessions
