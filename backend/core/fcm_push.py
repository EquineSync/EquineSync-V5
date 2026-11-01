"""core/fcm_push.py — Firebase Cloud Messaging transport for the Capacitor shell
(FD-2026-09-11-02).

The shell (frontend/ios, frontend/android) registers Firebase Cloud Messaging
tokens on both platforms; the backend sends through the FCM HTTP v1 API. The
Expo transport in ``notifications.py`` stays for the retired proof harness.

Configuration (never committed; see the mobile build runbook section 9):

* ``FCM_PROJECT_ID``: the Firebase project id.
* ``FCM_SERVICE_ACCOUNT_FILE``: path to the service-account JSON on the
  service (or ``GOOGLE_APPLICATION_CREDENTIALS``, which google-auth honours).

``fcm_configured()`` is False until both are present, and the proof route
answers 503 rather than attempting a send. Delivery beyond the founder's
proof stays behind the existing notification gates.

Diagnostics never carry the device token, the message body, or the raw
provider payload: only the HTTP status, whether a message id came back,
and the FCM error code.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

import httpx

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
PROVIDER = "fcm"

# FCM registration tokens are opaque; they are long, URL-safe, and carry a
# colon. Anything Expo-shaped is refused so a harness token cannot be
# registered as a shell token by mistake.
TOKEN_MIN = 64
TOKEN_MAX = 4096
TOKEN_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:_-")


def project_id() -> str:
    return (os.environ.get("FCM_PROJECT_ID") or "").strip()


def service_account_file() -> str:
    return (os.environ.get("FCM_SERVICE_ACCOUNT_FILE") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or "").strip()


def fcm_configured() -> bool:
    path = service_account_file()
    return bool(project_id()) and bool(path) and os.path.isfile(path)


def valid_fcm_token(token: str) -> bool:
    value = (token or "").strip()
    if not (TOKEN_MIN <= len(value) <= TOKEN_MAX):
        return False
    if value.startswith("ExponentPushToken[") or value.startswith("ExpoPushToken["):
        return False
    return all(ch in TOKEN_CHARS for ch in value)


def access_token() -> str:
    """An OAuth access token for the messaging scope from the service account."""
    from google.oauth2 import service_account  # google-auth is a backend requirement
    from google.auth.transport.requests import Request

    credentials = service_account.Credentials.from_service_account_file(service_account_file(), scopes=[FCM_SCOPE])
    credentials.refresh(Request())
    return credentials.token


def fcm_diagnostics(payload: object) -> Dict[str, Any]:
    """Safe fields from an FCM response: the error status and code only."""
    if not isinstance(payload, dict):
        return {}
    error = payload.get("error")
    out: Dict[str, Any] = {"message_id_present": bool(payload.get("name"))}
    if isinstance(error, dict):
        out["fcm_error_status"] = error.get("status")
        details = error.get("details")
        if isinstance(details, list):
            for item in details:
                if isinstance(item, dict) and item.get("errorCode"):
                    out["fcm_error_code"] = item.get("errorCode")
                    break
    return {key: value for key, value in out.items() if value is not None}


async def send_message(
    token: str,
    *,
    title: str,
    body: str,
    data: Optional[Dict[str, str]] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    bearer: Optional[str] = None,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Send one notification through FCM HTTP v1. Returns diagnostics only.

    ``transport`` and ``bearer`` exist for tests, which stand in for Google's
    endpoint and the service account; production callers pass neither.

    A push is drawn on the lock screen, so only a generic preview is sent
    (core/lock_screen, FF-48-R003); anything else raises before any request.
    """
    from core.lock_screen import require_generic
    require_generic(title, body, data)
    if bearer is None:
        if not fcm_configured():
            return {"provider": PROVIDER, "provider_ok": False, "error": "fcm_not_configured"}
        bearer = access_token()
    message: Dict[str, Any] = {
        "token": token,
        "notification": {"title": title, "body": body},
        "data": {str(k): str(v) for k, v in (data or {}).items()},
        "android": {"priority": "high"},
        "apns": {"payload": {"aps": {"sound": "default"}}},
    }
    url = FCM_SEND_URL.format(project_id=project_id() or "unset")
    async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
        response = await client.post(url, json={"message": message}, headers={"Authorization": f"Bearer {bearer}"})
    content_type = response.headers.get("content-type", "")
    payload = response.json() if content_type.startswith("application/json") else {}
    result: Dict[str, Any] = {
        "provider": PROVIDER,
        "http_status": response.status_code,
        "provider_ok": response.status_code < 400 and bool(isinstance(payload, dict) and payload.get("name")),
        "provider_response_shape": "json" if payload else "non_json",
    }
    result.update(fcm_diagnostics(payload))
    return result
