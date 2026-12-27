"""FF-29-R011 PR 1: the email service's signed delivery events for notification emails (core/notification_email_evidence).

Its own route and secret (the lead's Q8 (a), 8128195844), so the invoice webhook (routes/invoice_email_webhook.py) is
untouched. 404 unless ``email_delivery_evidence`` and ``dispatch_ledger`` are both on; 503 without a usable
``RESEND_NOTIFICATION_WEBHOOK_SECRET``; 400 for a signature that doesn't verify, as the invoice route answers. Setting
the endpoint and its secret in the email service is a hosting step.
"""
import base64
import hashlib
import json
import os

from fastapi import APIRouter, HTTPException, Request

from core import notification_email_evidence as evidence

MAX_BODY = 65536
SECRET_ENV = "RESEND_NOTIFICATION_WEBHOOK_SECRET"


def verify(raw, headers, secret):
    import resend
    if not secret or not secret.startswith("whsec_"):
        raise HTTPException(503, "Notification email webhook is not configured")
    try:
        if len(base64.b64decode(secret[6:], validate=True)) < 16:
            raise ValueError()
    except ValueError:
        raise HTTPException(503, "Notification email webhook is not configured") from None
    try:
        identifier = headers.get("svix-id")
        if not identifier or len(identifier) > 200:
            raise ValueError()
        # As the invoice route: the SDK compares the digest but doesn't enforce the v1 prefix.
        signatures = " ".join(p for p in headers.get("svix-signature", "").split() if p.startswith("v1,"))
        resend.Webhooks.verify({"payload": raw.decode("utf-8"), "headers": {
            "id": identifier, "timestamp": headers.get("svix-timestamp"), "signature": signatures},
            "webhook_secret": secret})
        return json.loads(raw)
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise HTTPException(400, "Invalid notification email webhook") from None


def build_router(db):
    router = APIRouter()

    @router.post("/webhook/resend-notification-delivery")
    async def receive(request: Request):
        if not evidence.enabled():
            raise HTTPException(404, "Not Found")
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > MAX_BODY:
                raise HTTPException(413, "Notification email webhook is too large")
        payload = verify(bytes(raw), request.headers, os.getenv(SECRET_ENV, "").strip())
        try:
            event = evidence.parse_event(payload, request.headers["svix-id"], hashlib.sha256(raw).hexdigest())
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(400, "Invalid notification delivery event") from None
        if event is None:
            return {"received": True, "status": "ignored"}
        from notifications import DELIVERY_COLLECTION
        return await evidence.ingest(db, DELIVERY_COLLECTION, event)

    return router
