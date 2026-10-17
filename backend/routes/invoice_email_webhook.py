"""Anonymous, signed Resend delivery evidence; unavailable without its secret."""
import base64
import hashlib
import json
import os

from fastapi import APIRouter, HTTPException, Request
from core.invoice_email_delivery import ingest, parse_event

MAX_BODY = 65536


def verify(raw, headers, secret):
    import resend
    if not secret or not secret.startswith('whsec_'):
        raise HTTPException(503, 'Invoice email webhook is not configured')
    try:
        if len(base64.b64decode(secret[6:], validate=True)) < 16:
            raise ValueError()
    except ValueError:
        raise HTTPException(503, 'Invoice email webhook is not configured') from None
    try:
        identifier = headers.get('svix-id')
        if not identifier or len(identifier) > 200:
            raise ValueError()
        # SDK 2.30.1 compares the digest but does not enforce the v1 prefix.
        signatures = ' '.join(p for p in headers.get('svix-signature', '').split() if p.startswith('v1,'))
        resend.Webhooks.verify({'payload': raw.decode('utf-8'), 'headers': {
            'id': identifier, 'timestamp': headers.get('svix-timestamp'), 'signature': signatures},
            'webhook_secret': secret})
        return json.loads(raw)
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise HTTPException(400, 'Invalid invoice email webhook') from None


def build_router(db):
    router = APIRouter()

    @router.post('/webhook/resend-invoice-delivery')
    async def receive(request: Request):
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > MAX_BODY:
                raise HTTPException(413, 'Invoice email webhook is too large')
        payload = verify(bytes(raw), request.headers, os.getenv('RESEND_INVOICE_WEBHOOK_SECRET', '').strip())
        try:
            event = parse_event(payload, request.headers['svix-id'], hashlib.sha256(raw).hexdigest())
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(400, 'Invalid invoice delivery event') from None
        if event is None:
            return {'received': True, 'status': 'ignored'}
        return await ingest(db, event)

    return router
