"""FF-30-R006 F1a: a completed DocuSign agreement is checked against DocuSign, and its signed copy and certificate are
kept privately with their sha256. Requirement: "When enabled, full execution requires validated signer
evidence/certificate/hash, not a local button or generic callback". Lead FQ-1 and FQ-2, 22 Nov 2026.

On only with both COMMS_FEATURES=docusign_signed_copies and signature_webhook_gate. The check runs from the gated
webhook path, so either switch alone changes nothing. In F1b, lease start and guardian consent wait for it, and the
signers and the people the founder named (SC-2) can open the copy. An agreement's approved change waits for it too,
and an agreement is amended only once its own copy is verified.

``signed_copy`` on a document request:
- pending: to be checked at ``next_at``. A completed event marks it, then a check runs; the hourly retry takes the rest.
- verified: DocuSign's envelope checked out, and both PDFs are stored privately with their sha256.
- failed: DocuSign or the store could not be reached after MAX_ATTEMPTS tries.
- mismatch: what DocuSign holds does not match what EquineSync sent; never verified.
Failed and mismatch are for staff: F1b shows them in Documents. They never set ``provider_attention``, which the
signer's own documents page shows and the signer cannot act on. ``signed_copy`` is private to the backend
(``PRIVATE_DOCUMENT_FIELDS``). Records and logs carry an error code only, never a value from DocuSign: its times are
parsed and stored as UTC."""
import asyncio
import hashlib
import json
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import HTTPError as TransportError   # what raw.read1 raises: not a requests error

from core import comms_features
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION

logger = logging.getLogger(__name__)

FEATURE = comms_features.DOCUSIGN_SIGNED_COPIES
FIELD = "signed_copy"
TERM_PENDING = "docusign_send.pending_boarding_proof"
EVIDENCE = "signed_copy_verified"
PENDING, VERIFIED, FAILED, MISMATCH = "pending", "verified", "failed", "mismatch"
FINAL = (VERIFIED, FAILED, MISMATCH)
MAX_BYTES = 20 * 1024 * 1024
MAX_ATTEMPTS = 5
BACKOFF = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2), timedelta(hours=6))   # between tries
CLAIM = timedelta(minutes=15)   # one check at a time per copy; a check that died is taken over after this
RETRY_LIMIT = 50
READ_DEADLINE = 120             # seconds for one DocuSign read in all, not only each wait on the socket
WAIT_MARGIN = 5                 # past the deadline, the check stops waiting for a read that is still blocked
STORE_DEADLINE = 60             # seconds for each private write
JSON_LIMIT = 2 * 1024 * 1024    # an envelope or a refusal is small
HOLD = timedelta(hours=24)      # a copy sent in the other mode waits, its tries unchanged
FOLLOWED_UP = "followed_up_at"  # on a verified copy: what waited on it (guardian consent, lease start) has run
_clock = time.monotonic
DOCUMENT_KIND, CERTIFICATE_KIND = "signed_agreement", "signed_agreement_certificate"
PDF_TYPE = "application/pdf"

_tasks: set = set()
# DocuSign's own workers: a read that is stuck where no deadline reaches (a name lookup) holds one of these, never a
# worker the rest of the backend shares through asyncio.to_thread (CodeRabbit on #1668).
_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="docusign-read")
_watching = threading.local()      # the watch of the read running on this thread, for the connections it opens


class Transient(Exception):
    """DocuSign or the store could not be reached: try again later. ``args[0]`` is an error code."""


class Mismatch(Exception):
    """What DocuSign holds does not match what EquineSync sent. ``args[0]`` is an error code."""


class LeaseStartUnfinished(Exception):
    """The lease this agreement put in effect is not finished yet (its lessee is not on the horse): another start of
    it is still running, or stopped half way. The copy is not followed up until a retried start finishes it."""


def _whole_check() -> float:
    """The longest a check can take, in seconds: its sign-in and three reads, each to its deadline and margin, and its
    two writes, each to theirs. A claim must cover it (CodeRabbit on #1668)."""
    return 4 * (READ_DEADLINE + WAIT_MARGIN) + 2 * STORE_DEADLINE


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return (comms_features.enabled(FEATURE, env)
            and comms_features.enabled(comms_features.SIGNATURE_WEBHOOK_GATE, env))


async def rests_on_verified_copy(db, request_doc: Dict[str, Any]) -> bool:
    """FF-30-R006: with the switch on, what rests on a signed agreement waits for a verified signed copy: a lease's start
    (core/lease_agreements), and a change to an agreement (core/agreement_amendments), by this one rule. The copy is the
    request's own, or for a minor's agreement the counted guardian copy's. A minor's request is never sent itself
    (resolve_signers refuses it: minor_goes_to_guardians), so its counted guardian copy is the only one it rests on.
    Off, always true."""
    return not enabled() or await copy_state(db, request_doc) == VERIFIED


async def copy_state(db, request_doc: Dict[str, Any]) -> Optional[str]:
    """Where the signed copy a request rests on stands (see rests_on_verified_copy): None when none is recorded yet."""
    own = (request_doc.get(FIELD) or {}).get("state")
    if own == VERIFIED:
        return own
    from core import guardian_envelopes
    row_id = (request_doc.get(guardian_envelopes.CONSENT_FIELD) or {}).get("row_id")
    if not row_id:
        return own
    counted = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {"id": row_id, "barn_id": request_doc.get("barn_id"), guardian_envelopes.PARENT_FIELD: request_doc.get("id")},
        {"_id": 0, FIELD: 1})
    return ((counted or {}).get(FIELD) or {}).get("state")


def key_for(kind: str, barn_id: str, request_id: str, sha256: str) -> str:
    return f"{barn_id}/{kind}/{request_id}/{sha256}.pdf"


def _now(now: Optional[datetime] = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _mode(env: Optional[Mapping[str, str]] = None) -> str:
    from core import docusign_envelopes
    return docusign_envelopes.mode(env)


def _order(value: Any) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1


def _utc(value: Any, code: str) -> str:
    """A time DocuSign gave, as UTC in this module's own format, or Mismatch: its text is never stored as sent."""
    from core.signature_webhook_gate import _instant
    parsed = _instant(value) if isinstance(value, str) else None
    if parsed is None:
        raise Mismatch(code)
    return parsed.astimezone(timezone.utc).isoformat()


def _account(env: Optional[Mapping[str, str]] = None) -> str:
    from core import docusign_envelopes
    return str(docusign_envelopes._env(env).get("DOCUSIGN_ACCOUNT_ID") or "").strip().lower()


def _checkable(row: Optional[Dict[str, Any]]) -> bool:
    """A completed envelope that EquineSync sent."""
    return bool(row and (row.get("local_status") or row.get("status")) == "completed"
                and row.get("provider_envelope_id") and (row.get("docusign_send") or {}).get("state") == "sent")


def is_checkable(row: Optional[Dict[str, Any]]) -> bool:
    """``_checkable`` by a public name, for the lists that say a signed copy is still to be checked (F1c)."""
    return _checkable(row)


def check_pdf(data: bytes, what: str) -> None:
    if len(data) > MAX_BYTES:
        raise Mismatch(f"{what}_too_large")
    if not data.startswith(b"%PDF-"):
        raise Mismatch(f"{what}_not_pdf")


def check_envelope(row: Dict[str, Any], envelope: Dict[str, Any]) -> Dict[str, Any]:
    """The envelope is the one EquineSync sent for this request, completed by exactly the signers it was sent to."""
    from core.docusign_envelopes import REQUEST_ID_FIELD
    if envelope.get("envelopeId") and envelope["envelopeId"] != row["provider_envelope_id"]:
        raise Mismatch("envelope_id_mismatch")
    if str(envelope.get("status") or "").lower() != "completed" or not envelope.get("completedDateTime"):
        raise Mismatch("envelope_not_completed")
    fields = {f.get("name"): f.get("value")
              for f in ((envelope.get("customFields") or {}).get("textCustomFields") or [])}
    if fields.get(REQUEST_ID_FIELD) != row["id"]:
        raise Mismatch("envelope_request_mismatch")
    expected = sorted(_order(s.get("routing_order"))
                      for s in (((row.get("docusign_send") or {}).get("sent") or {}).get("signers") or []))
    if not expected:
        raise Mismatch("envelope_signers_unknown")
    signers = sorted((envelope.get("recipients") or {}).get("signers") or [],
                     key=lambda s: _order(s.get("routingOrder")))
    if [_order(s.get("routingOrder")) for s in signers] != expected:
        raise Mismatch("envelope_signers_mismatch")
    for signer in signers:
        if str(signer.get("status") or "").lower() != "completed" or not signer.get("signedDateTime"):
            raise Mismatch("envelope_signer_not_completed")
    return {"envelope_completed_at": _utc(envelope["completedDateTime"], "envelope_time_unreadable"),
            "signers": [{"routing_order": _order(s.get("routingOrder")),
                         "signed_at": _utc(s["signedDateTime"], "envelope_time_unreadable")} for s in signers]}


def _session(env: Optional[Mapping[str, str]]) -> Dict[str, str]:
    """One DocuSign sign-in for a whole check (synchronous: run it on DocuSign's own workers). Raises Transient. The
    shared session refuses a base that is not DocuSign's before it signs in; the base it returns is checked again."""
    from core import docusign_envelopes
    try:
        session = docusign_envelopes._session(docusign_envelopes._env(env))
    except docusign_envelopes.DocuSignSignInFailed as failure:
        raise Transient("docusign_host_refused" if failure.code == "docusign_host_refused"
                        else "docusign_sign_in_failed")
    except Exception:  # noqa: BLE001 - a sign-in that failed is retried; its detail is not recorded
        raise Transient("docusign_sign_in_failed")
    if not docusign_envelopes.trusted_base(session.get("base")):
        raise Transient("docusign_host_refused")
    return session


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Watch:
    """The sockets one read connects, each held through a duplicate of its descriptor from the moment it connects, so
    that at the deadline the watchdog can shut it down in any phase: the TLS handshake, the response's headers or its
    body, whether or not http.client still holds it (CodeRabbit on #1668). A shutdown acts on the connection, not on
    one descriptor, so the read's own receive wakes. The duplicates are closed when the read ends."""

    def __init__(self) -> None:
        self.fired = threading.Event()
        self._lock = threading.Lock()
        self._held: list = []

    def hold(self, sock: socket.socket) -> None:
        with self._lock:
            held = sock.dup()
            self._held.append(held)
            if self.fired.is_set():          # the deadline passed while it was connecting
                _shut(held)

    def fire(self) -> bool:
        """Whether it held any socket to shut down."""
        with self._lock:
            self.fired.set()
            for held in self._held:
                _shut(held)
            return bool(self._held)

    def close(self) -> None:
        with self._lock:
            for held in self._held:
                try:
                    held.close()
                except OSError:
                    pass
            self._held.clear()


def _held(sock: socket.socket) -> socket.socket:
    watch = getattr(_watching, "watch", None)
    if watch is not None:
        watch.hold(sock)
    return sock


class _HTTPConnection(HTTPConnection):
    def _new_conn(self) -> socket.socket:
        return _held(super()._new_conn())


class _HTTPSConnection(HTTPSConnection):
    def _new_conn(self) -> socket.socket:      # before TLS wraps it, so a handshake is covered too
        return _held(super()._new_conn())


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _HTTPConnection


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _HTTPSConnection


class _Adapter(HTTPAdapter):
    """requests' own adapter, whose connections hand their sockets to the read's watch. A proxy's pool would connect
    instead, unwatched, so DocuSign reads use no proxy (``trust_env`` off in ``_fetch``; CodeRabbit on #1668)."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}


def _abort(watch: _Watch, box: Dict[str, Any]) -> None:
    """The watchdog, at the deadline: every socket the read connected is shut down. Only when it holds none (a test's
    fake response, a read that has just ended and closed them, or one still looking up the name or connecting, which
    ``hold`` then shuts at once; review at 460b6703) is the response's own shut down through urllib3,
    which keeps the socket's shutdown even once http.client has let the connection go (review at 4c22f533); a held
    socket is shut under the watch's lock, so never once the read has closed it (review at 0763a87b). Anything read
    after this is refused."""
    if watch.fire():
        return
    raw = getattr(box.get("response"), "raw", None)
    try:
        shutdown = getattr(raw, "shutdown", None)
        if shutdown is not None:
            shutdown()
            return
        sock = getattr(getattr(raw, "connection", None), "sock", None)
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except Exception:  # noqa: BLE001 - a response closing under the watchdog (review at e353a6ed); refused anyway
        pass


def _read(response: Any, limit: int, deadline: float, fired: Optional[threading.Event] = None) -> bytes:
    """The body, no further than just past ``limit``, within the read's total deadline: each wait on the socket is
    bounded by its own timeout, but a slow trickle is not (CodeRabbit on #1668). One receive at a time
    (urllib3's ``read1``), so the deadline is checked after each, not after each 64 KiB that a trickle may take
    minutes to fill (review at 1afb5aea); a receive still waiting at the deadline is woken by the watchdog, and
    anything read once it has fired is refused, so a body cut short is never taken for a whole one."""
    read1 = getattr(getattr(response, "raw", None), "read1", None)
    if read1 is not None:
        chunks = iter(lambda: read1(64 * 1024, decode_content=True), b"")
    else:
        chunks = response.iter_content(chunk_size=64 * 1024)
    data = bytearray()
    for chunk in chunks:
        data.extend(chunk)
        if len(data) > limit:
            break
        if _clock() > deadline or (fired is not None and fired.is_set()):
            raise Transient("docusign_read_timeout")
    if fired is not None and fired.is_set():
        raise Transient("docusign_read_timeout")
    return bytes(data)


def _error_code(body: bytes) -> str:
    """DocuSign's error code on a refusal, only to compare: it is never recorded."""
    try:
        parsed = json.loads(body)
    except Exception:  # noqa: BLE001 - an unreadable refusal is only "not this code"
        return ""
    return str(parsed.get("errorCode") or "") if isinstance(parsed, dict) else ""


def _fetch(session: Dict[str, str], path: str, *, params: Optional[Dict[str, str]] = None, kind: str = "json") -> Any:
    """One GET against the DocuSign account (synchronous: run it in a thread). JSON for ``kind="json"``, else the
    body's bytes, read no further than just past MAX_BYTES. A 404, or DocuSign's 400 ENVELOPE_DOES_NOT_EXIST, means
    the envelope is not in this account (Mismatch); any other failure is Transient. From the moment its socket
    connects, the read is bounded by READ_DEADLINE: the watchdog is armed before the request (CodeRabbit on #1668).
    The connect itself has its own 30-second timeout for each address, and a name lookup none; either holds one of
    DocuSign's own workers (review at 0763a87b). The response is always closed."""
    deadline = _clock() + READ_DEADLINE
    watch, box = _Watch(), {}
    watchdog = threading.Timer(max(0.0, deadline - _clock()), _abort, args=(watch, box))
    watchdog.daemon = True
    http = requests.Session()               # its own connections, so the sockets it holds are this read's alone
    # No proxy (its pool would connect unwatched), no netrc (it would replace the token) and no CA bundle from the
    # environment: a DocuSign read connects itself, to DocuSign (CodeRabbit on #1668). The sign-in (in
    # docusign_envelopes) still takes requests' defaults: were an egress proxy ever required, it would sign in and
    # then every read here would fail as docusign_unreachable (review at 8a08740d).
    http.trust_env = False
    http.mount("https://", _Adapter())
    http.mount("http://", _Adapter())
    try:
        _watching.watch = watch
        watchdog.start()
        try:
            response = box["response"] = http.get(f"{session['base']}{path}", headers={"Authorization": session["auth"]},
                                                  params=params, timeout=30, stream=True)
        except requests.RequestException:
            raise Transient("docusign_read_timeout" if watch.fired.is_set() else "docusign_unreachable")
        try:
            missing = response.status_code == 404 or (
                response.status_code == 400
                and _error_code(_read(response, JSON_LIMIT, deadline, watch.fired)) == "ENVELOPE_DOES_NOT_EXIST")
            if missing:
                raise Mismatch("envelope_not_found" if kind == "json" else f"{kind}_not_found")
            if response.status_code != 200:
                raise Transient("docusign_read_failed")
            if kind == "json":
                try:
                    return json.loads(_read(response, JSON_LIMIT, deadline, watch.fired))
                except ValueError:
                    raise Transient("docusign_read_failed")
            return _read(response, MAX_BYTES, deadline, watch.fired)
        finally:
            response.close()
    except (Mismatch, Transient):
        raise
    except (requests.RequestException, TransportError):
        raise Transient("docusign_read_timeout" if watch.fired.is_set() else "docusign_read_failed")
    except Exception:
        if watch.fired.is_set():   # a socket shut down under a read can raise oddly (SSL); it is the deadline either way
            raise Transient("docusign_read_timeout")
        raise
    finally:
        _watching.watch = None
        watchdog.cancel()
        http.close()
        watch.close()


async def _within(code: str, call: Any, *args: Any, **kwargs: Any) -> Any:
    """``call`` on DocuSign's own workers, and the check waits for it no longer than the deadline and a margin
    (CodeRabbit on #1668); Transient ``code`` when it is still running then, or ``docusign_busy`` when it never
    started because every worker was taken (review at 0763a87b): DocuSign was never asked. That is exact: the call
    never ran when the wait's timeout could still cancel it (review at 8a08740d). A read's own watchdog ends its
    thread at the deadline; what no deadline reaches holds one of DocuSign's workers, never a shared one."""
    future = _READS.submit(call, *args, **kwargs)
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), timeout=READ_DEADLINE + WAIT_MARGIN)
    except asyncio.TimeoutError:
        raise Transient("docusign_busy" if future.cancelled() else code)


async def _fetch_within(session: Dict[str, str], path: str, *, params: Optional[Dict[str, str]] = None,
                        kind: str = "json") -> Any:
    return await _within("docusign_read_timeout", _fetch, session, path, params=params, kind=kind)


def _read_pdf(session: Dict[str, str], path: str, params: Optional[Dict[str, str]], kind: str) -> Any:
    """A PDF from DocuSign, checked, and its sha256, all on the read's own worker and within its bound, so no step of
    a check waits on a worker the rest of the backend shares (CodeRabbit on #1668)."""
    data = _fetch(session, path, params=params, kind=kind)
    check_pdf(data, kind)
    return data, hashlib.sha256(data).hexdigest()


async def _check_and_store(row: Dict[str, Any], *, env: Optional[Mapping[str, str]]) -> tuple[dict, Optional[bytes]]:
    import storage
    envelope_id = row["provider_envelope_id"]
    session = await _within("docusign_sign_in_failed", _session, env)
    envelope = await _fetch_within(session, f"/envelopes/{envelope_id}", params={"include": "recipients,custom_fields"})
    if not isinstance(envelope, dict):
        raise Transient("docusign_read_failed")
    checked = check_envelope(row, envelope)
    document, document_sha = await _within("docusign_read_timeout", _read_pdf, session,
                                           f"/envelopes/{envelope_id}/documents/combined", {"certificate": "false"},
                                           "document")
    certificate, certificate_sha = await _within("docusign_read_timeout", _read_pdf, session,
                                                 f"/envelopes/{envelope_id}/documents/certificate", None,
                                                 "certificate")
    provider = storage.get_provider()
    try:
        # Each write within its own deadline, which the claim's length counts (CodeRabbit on #1668). A write still
        # running after it cannot be stopped: it lands at the key of the bytes it holds (their sha256), the key a
        # later check uses only if DocuSign sends the same bytes again; otherwise it is a private copy no record
        # names, under this request's own prefix. The retry ends its pass at such a copy (review at 8a08740d).
        document_key = await asyncio.wait_for(provider.put_private(
            key_for(DOCUMENT_KIND, row["barn_id"], row["id"], document_sha), document, PDF_TYPE), STORE_DEADLINE)
        certificate_key = await asyncio.wait_for(provider.put_private(
            key_for(CERTIFICATE_KIND, row["barn_id"], row["id"], certificate_sha), certificate, PDF_TYPE),
            STORE_DEADLINE)
    except asyncio.TimeoutError:
        raise Transient("storage_write_timeout")
    except storage.StorageUnavailable:
        raise Transient("storage_unavailable")
    except Exception:  # noqa: BLE001 - the store's own error is not recorded
        raise Transient("storage_write_failed")
    sent = (row.get("docusign_send") or {}).get("sent") or {}
    kept = {**checked, "document_sha256": document_sha, "certificate_sha256": certificate_sha,
            "document_bytes": len(document), "certificate_bytes": len(certificate),
            "document_key": document_key, "certificate_key": certificate_key,
            "mode": sent.get("mode") or _mode(env)}
    if sent.get("boarding_term") and envelope.get("envelopeId") == envelope_id:
        kept["envelope_id"] = envelope_id
    if sent.get("execution_proof"):
        from core import boarding_agreement_terms as boarding
        if boarding.recipients_match(row, envelope):
            return kept, document
    return kept, None


async def _settle_boarding_proof(db, row, pending, *, now, document=None):
    """Only the term is outstanding. Use the already-kept copy and the
    recipient match recorded at verification. The dated offer, envelope and
    both retained hashes must still be the ones that established that match.
    """
    import storage
    from core import boarding_agreement_terms as boarding

    sent = row["docusign_send"]["sent"]
    copy = row[FIELD]
    scope = {"id": row["id"], "barn_id": row["barn_id"], "template_id": row["template_id"],
             "subject_user_id": row["subject_user_id"], "provider_envelope_id": pending["envelope_id"],
             "local_status": "completed", "provider_completion_evidence": EVIDENCE,
             "accepted_boarding_term": {"$exists": False}, "docusign_send.sent": sent,
             f"{FIELD}.state": VERIFIED, f"{FIELD}.document_sha256": pending["document_sha256"],
             f"{FIELD}.certificate_sha256": pending["certificate_sha256"]}
    if sent.get("offer_sha256") != pending["offer_sha256"]:
        return
    requests = db[DOCUMENT_REQUESTS_COLLECTION]
    claim = pending
    if document is None:
        at = _now(now)
        if pending["next_at"] > at.isoformat():
            return
        claim = {**pending, "attempts": pending["attempts"] + 1, "next_at": (at + CLAIM).isoformat()}
        result = await requests.update_one({**scope, TERM_PENDING: pending}, {"$set": {TERM_PENDING: claim}})
        if not result.matched_count:
            return
    held = {**scope, TERM_PENDING: claim}
    try:
        if document is None:
            document = await asyncio.wait_for(storage.get_provider().fetch(copy["document_key"]), STORE_DEADLINE)
        if not document or len(document) > MAX_BYTES or hashlib.sha256(document).hexdigest() != pending["document_sha256"]:
            raise Transient("kept_document_unavailable")
        matches = await _within("boarding_proof_unavailable", boarding.execution_matches, sent, document)
        fact = boarding.fact_from_proof(row, sent, copy) if matches else None
    except Exception:  # Storage and worker failures leave the independent obligation due again.
        delay = BACKOFF[min(claim["attempts"], len(BACKOFF)) - 1]
        await requests.update_one(held, {"$set": {f"{TERM_PENDING}.next_at": (_now(now) + delay).isoformat()}})
        return
    update = {"$unset": {TERM_PENDING: ""}}
    if fact:
        update["$set"] = {"accepted_boarding_term": fact}
    await requests.update_one(held, update)


async def _write(db, row: Dict[str, Any], fields: Dict[str, Any], at: datetime, claim: Optional[str] = None) -> str:
    """Compare-and-set from a state that is not final, so a replay or a slower check never changes a final one, and
    only by the check that still holds the claim: one whose claim was taken over records nothing (CodeRabbit on
    #1668), whatever it found."""
    state = fields["state"]
    copy = dict(fields)
    pending = copy.pop("pending_boarding_proof", None)
    update: Dict[str, Any] = {FIELD: copy}
    if state == VERIFIED:
        update["provider_completion_evidence"] = EVIDENCE
    match: Dict[str, Any] = {"id": row["id"], "barn_id": row["barn_id"], f"{FIELD}.state": {"$nin": list(FINAL)}}
    if pending or copy.get("envelope_id"):
        match.update({"local_status": "completed", "provider_envelope_id": row["provider_envelope_id"],
                      "docusign_send.sent": row["docusign_send"]["sent"]})
    if pending:
        update[TERM_PENDING] = pending
    if claim:
        match[f"{FIELD}.claimed_until"] = claim
    result = await db[DOCUMENT_REQUESTS_COLLECTION].update_one(match, {"$set": update})
    if not getattr(result, "matched_count", 0):
        current = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": row["id"], "barn_id": row["barn_id"]},
                                                                  {"_id": 0, FIELD: 1}) or {}
        return (current.get(FIELD) or {}).get("state") or PENDING   # what is stored, never what was refused
    if state in FINAL:
        from core import audit
        await audit.record(action=f"document_request.signed_copy_{state}", actor_email="docusign-signed-copies@system",
                           actor_role="system", barn_id=row["barn_id"], resource_type="document_request",
                           resource_id=row["id"], metadata={"state": state, "code": fields.get("reason") or
                                                            fields.get("last_error")}, _db=db)
        logger.info("signed copy %s for document request %s (%s)", state, row["id"],
                    fields.get("reason") or fields.get("last_error") or "ok")
    return state


async def fetch_and_verify(db, doc: Dict[str, Any], *, env: Optional[Mapping[str, str]] = None,
                           now: Optional[datetime] = None, report: Optional[Dict[str, bool]] = None) -> Optional[str]:
    """Check one completed request's envelope and keep its signed copy. Returns the state reached, or None when
    there is nothing to check. Never raises: the webhook and the retry call it. ``report`` (the retry's) is told
    whether a check ran and whether its result could not be recorded."""
    if not enabled(env):
        return None
    at = _now(now)
    try:
        row = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": doc.get("id"), "barn_id": doc.get("barn_id")},
                                                              {"_id": 0})
        if not _checkable(row):
            return None
        signed = row.get(FIELD) or {}
        if signed.get("state") in FINAL:
            due = signed.get("follow_up_next_at")
            if not signed.get(FOLLOWED_UP) and (not due or datetime.fromisoformat(due) <= at):
                # What waited on it has not run yet (reviews at c74c9382, 75e707f3), and any backoff is over
                # (CodeRabbit on #1690).
                await _follow_up(db, row, report, now)
            return signed["state"]
        if signed.get("state") == PENDING and signed.get("next_at") and \
                datetime.fromisoformat(signed["next_at"]) > at:
            return PENDING                                  # a replayed event waits for the backoff
        tried = {f"{FIELD}.attempts": signed["attempts"] if "attempts" in signed else {"$exists": False}}
        sent = (row.get("docusign_send") or {}).get("sent") or {}
        mode_now = _mode(env)
        held = None
        if sent.get("mode") and sent["mode"] != mode_now:
            held = "docusign_mode_changed" if mode_now in ("sandbox", "live") else "docusign_not_configured"
        elif sent.get("account_id") and str(sent["account_id"]).strip().lower() != _account(env):
            held = "docusign_account_changed"
        if held:
            # Read only from the account that sent it: another answers "not found", which must never finalize the
            # copy (CodeRabbit on #1668). Held, its tries unchanged, until this deployment is in that mode and account;
            # never over a claim that is still live, so a check another deployment is running keeps it.
            await db[DOCUMENT_REQUESTS_COLLECTION].update_one(
                {"id": row["id"], "barn_id": row["barn_id"], f"{FIELD}.state": {"$nin": list(FINAL)}, **tried,
                 "$or": [{f"{FIELD}.claimed_until": {"$exists": False}},
                         {f"{FIELD}.claimed_until": {"$lte": at.isoformat()}}]},
                {"$set": {FIELD: {"state": PENDING, "attempts": int(signed.get("attempts") or 0),
                                  "next_at": (at + HOLD).isoformat(), "last_error": held,
                                  "last_attempt_at": at.isoformat()}}})
            return PENDING
        attempts = int(signed.get("attempts") or 0) + 1
        # Claim the check: DocuSign's envelope-completed and recipient-completed events arrive together, and the
        # retry may meet a check still running. One check at a time; one that died is taken over after CLAIM.
        # The tries it read must still be the tries stored: a check that read the row before another moved it on
        # does not run again before its backoff.
        # Its time is taken when the claim is made, not when the row was read (CodeRabbit on #1668).
        claim_from = _now(now)
        claim = (claim_from + CLAIM).isoformat()
        asked = _clock()
        claimed = await db[DOCUMENT_REQUESTS_COLLECTION].update_one(
            {"id": row["id"], "barn_id": row["barn_id"], f"{FIELD}.state": {"$nin": list(FINAL)}, **tried,
             "$or": [{f"{FIELD}.claimed_until": {"$exists": False}},
                     {f"{FIELD}.claimed_until": {"$lte": claim_from.isoformat()}}]},
            {"$set": {f"{FIELD}.claimed_until": claim}})
        if not getattr(claimed, "matched_count", 0):
            return PENDING
        # The claim's end was set before its update ran. An update so slow that the claim no longer covers a whole
        # check (its sign-in, three reads and two writes, each to its deadline) starts none: another check could take
        # the copy over halfway and repeat the work (CodeRabbit on #1668). No try is counted; the claim runs out.
        if _clock() - asked > CLAIM.total_seconds() - _whole_check():
            return PENDING
        if report is not None:
            report["ran"] = True
        try:
            kept, term_document = await _check_and_store(row, env=env)
        except Mismatch as exc:
            if not (exc.args[0].endswith("_not_found") and not sent.get("account_id")):
                return await _finish(db, row, {"state": MISMATCH, "reason": exc.args[0], "attempts": attempts,
                                               "at": at.isoformat()}, at, claim, report, now)
            # Sent before its account was recorded: "not found" may only mean another account, so it is tried
            # again and, if it keeps failing, ends failed for staff, never a mismatch.
            code = "docusign_not_found_account_unknown"
        except Transient as exc:
            code = exc.args[0]
            if code == "storage_write_timeout" and report is not None:
                report["store_timed_out"] = True
        except Exception as exc:  # noqa: BLE001 - its text may hold a provider value
            logger.warning("signed copy check for document request %s failed: %s", row["id"], type(exc).__name__)
            code = "unexpected"
        else:
            copy = {"state": VERIFIED, **kept, "attempts": attempts, "fetched_at": at.isoformat()}
            fields = copy
            if term_document is not None:
                pending = {"envelope_id": row["provider_envelope_id"], "offer_sha256": sent.get("offer_sha256"),
                           "document_sha256": kept["document_sha256"], "certificate_sha256": kept["certificate_sha256"],
                           "next_at": (_now(now) + CLAIM).isoformat(), "attempts": 1}
                fields = {**copy, "pending_boarding_proof": pending}
            state = await _finish(db, row, fields, at, claim, report, now)
            if term_document is not None and state == VERIFIED:
                try:
                    await _settle_boarding_proof(db, {**row, FIELD: copy}, pending, now=now, document=term_document)
                except Exception:  # The copy is final. Its outstanding claim survives a failed database write.
                    logger.warning("boarding proof result could not be recorded for request %s", row["id"])
                    if report is not None:
                        report["unrecorded"] = True
            return state
        if attempts >= MAX_ATTEMPTS:
            return await _finish(db, row, {"state": FAILED, "attempts": attempts, "last_error": code,
                                           "failed_at": at.isoformat()}, at, claim, report, now)
        return await _write(db, row, {"state": PENDING, "attempts": attempts,
                                      "next_at": (at + BACKOFF[attempts - 1]).isoformat(), "last_error": code,
                                      "last_attempt_at": at.isoformat()}, at, claim)
    except Exception as exc:  # noqa: BLE001 - never fail the caller; the retry finds a pending copy again
        logger.warning("signed copy check could not be recorded: %s", type(exc).__name__)
        if report is not None:
            report["unrecorded"] = True
        return None


async def _finish(db, row: Dict[str, Any], fields: Dict[str, Any], at: datetime, claim: Optional[str],
                  report: Optional[Dict[str, bool]], now: Optional[datetime]) -> str:
    """A final write, then its follow-up when the stored state is final (whoever wrote it)."""
    state = await _write(db, row, fields, at, claim)
    if state in FINAL:
        await _follow_up(db, row, report, now)
    return state


async def _follow_up(db, row: Dict[str, Any], report: Optional[Dict[str, bool]] = None,
                     now: Optional[datetime] = None) -> None:
    """FF-30-R006 F1b (lead FQ-1): once a copy is final, what waited on it goes ahead: the request's guardian copies are
    settled (a copy that failed or mismatched lets the next in order count, or sends the request to staff) and its
    lease is started (only on a verified copy), as the webhook does. Both change nothing when repeated. The copy is
    marked followed up only once both have run, so if either fails, or the process stops in between, the hourly retry
    runs them again, with backoff, and the pass is reported failed (reviews at c74c9382 and 75e707f3). The same
    holds when another start of the lease won while this one ran and has not finished it: a follow-up that lost the
    start does not mark the copy while the lessee is still missing from the horse (CodeRabbit on #1690; lead, 24 Nov
    2026). The settlement is called directly: its wrapper for the webhook never raises. Never raises itself: the copy
    is recorded."""
    from core import guardian_envelopes, lease_agreements
    requests_ = db[DOCUMENT_REQUESTS_COLLECTION]
    final = {"id": row["id"], "barn_id": row.get("barn_id"), f"{FIELD}.state": {"$in": list(FINAL)},
             f"{FIELD}.{FOLLOWED_UP}": {"$exists": False}}
    try:
        if row.get(guardian_envelopes.PARENT_FIELD):
            child = await requests_.find_one({"id": row["id"], "barn_id": row.get("barn_id")}, {"_id": 0})
            if child:
                await guardian_envelopes.settle(db, collection=DOCUMENT_REQUESTS_COLLECTION, child=child, background=True)
        await lease_agreements.start_linked_lease(db, row["id"])
        if await lease_agreements.lease_start_unfinished(db, row["id"]):
            raise LeaseStartUnfinished()
        marked = await requests_.update_one(final, {"$set": {f"{FIELD}.{FOLLOWED_UP}": _now().isoformat()}})
        if report is not None and getattr(marked, "modified_count", 0):
            report["followed_up"] = True
    except Exception as exc:  # noqa: BLE001 - its text may hold a provider value
        logger.warning("signed copy for document request %s is final, but what waited on it did not run: %s",
                       row.get("id"), type(exc).__name__)
        if report is not None:
            report["follow_up_failed"] = True
        try:
            current = await requests_.find_one(final, {"_id": 0, FIELD: 1}) or {}
            tries = int((current.get(FIELD) or {}).get("follow_up_attempts") or 0)
            failed_at = _now(now)          # from when it failed, not when the check began (CodeRabbit on #1690)
            await requests_.update_one(final, {
                "$set": {f"{FIELD}.follow_up_next_at": (failed_at + BACKOFF[min(tries, len(BACKOFF) - 1)]).isoformat()},
                "$inc": {f"{FIELD}.follow_up_attempts": 1}})
        except Exception:  # noqa: BLE001 - the retry still finds it, only without the backoff
            pass


def pass_failed(counts: Mapping[str, int]) -> bool:
    """Whether a retry pass marks its job failed: a result it could not record, or a follow-up that failed."""
    return bool(counts.get("unrecorded") or counts.get("follow_up_failed"))


async def mark_pending(db, doc: Dict[str, Any], *, now: Optional[datetime] = None) -> None:
    """A completed event: the copy is to be checked now. Written before the check runs, so the hourly retry finds it
    if the check never finishes. Once: a later event leaves it as it is. A failure here raises, so the webhook fails
    and DocuSign sends the event again; the resent event marks it (review at 23fae1cd)."""
    if not enabled() or not _checkable(doc):
        return
    # Keyed on the state, not the whole record, so a claim left by a check that died never stops a resent event.
    await db[DOCUMENT_REQUESTS_COLLECTION].update_one(
        {"id": doc["id"], "barn_id": doc["barn_id"], f"{FIELD}.state": {"$exists": False}},
        {"$set": {f"{FIELD}.state": PENDING, f"{FIELD}.attempts": 0, f"{FIELD}.next_at": _now(now).isoformat()}})


def check_soon(db, doc: Dict[str, Any]) -> None:
    """Run the check after the webhook answers: three downloads of up to 20 MB must not hold DocuSign's call."""
    task = asyncio.get_running_loop().create_task(fetch_and_verify(db, doc))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def drain() -> None:
    """Wait for checks started by ``check_soon`` (tests)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def completion_work_fields(envelope_id, stamp, *, changed_at=None, observed_at=None, env=None):
    """Publish the recovered status and its outstanding work in one request update."""
    from core import agreement_text_receipts as receipts

    values = {}
    if enabled(env):
        pending = {"state": PENDING, "attempts": 0, "next_at": stamp}
        values[FIELD] = {"$cond": [{"$eq": [{"$type": f"${FIELD}.state"}, "missing"]},
                                   {"$mergeObjects": [f"${FIELD}", {"$literal": pending}]}, f"${FIELD}"]}
    if receipts.enabled():
        work = {"envelope_id": envelope_id, "at": observed_at or stamp, "next_at": stamp, "provider_status_changed_at": changed_at}
        values[receipts.PENDING_SIGNED] = {"$cond": [
            {"$eq": [{"$type": f"${receipts.RECEIPTS_FIELD}.signed"}, "missing"]},
            {"$ifNull": [f"${receipts.PENDING_SIGNED}", {"$literal": work}]}, "$$REMOVE"]}
    return values


def recovered_completion_update(fields, envelope_id, stamp, *, env=None):
    values = {key: {"$literal": value} for key, value in fields.items()}
    values.update(completion_work_fields(envelope_id, stamp, observed_at=(fields.get("webhook_last_applied") or {}).get("at"),
                                         changed_at=fields.get("provider_status_changed_at"), env=env))
    return [{"$set": values}]


async def _reconcile_attached_boarding(db, *, env, now, limit):
    """Use spare hourly copy-check capacity for issued offers still awaiting a completion event."""
    from core import agreement_text_receipts as receipts
    from core import boarding_agreement_terms as boarding
    from core import docusign_envelopes as envelopes
    from core import signature_webhook_gate as gate
    from core.document_workflows import PROVIDER_DOCUSIGN, WORKFLOW_PROVIDER_SIGNATURE
    from pymongo import ReturnDocument

    mode = _mode(env)
    account = (envelopes._env(env).get("DOCUSIGN_ACCOUNT_ID") or "").strip()
    if not account or mode not in (envelopes.MODE_SANDBOX, envelopes.MODE_LIVE):
        return
    requests = db[DOCUMENT_REQUESTS_COLLECTION]
    next_check = "docusign_send.next_status_check_at"
    scope = {"document_type": boarding.DOCUMENT_TYPE, "provider": PROVIDER_DOCUSIGN, "workflow_kind": WORKFLOW_PROVIDER_SIGNATURE,
             "guardian_envelope_of": {"$exists": False}, "docusign_send.state": "sent",
             "docusign_send.sent.mode": mode, "docusign_send.sent.account_id": account,
             "docusign_send.sent.boarding_term": {"$type": "object"},
             "docusign_send.sent.attempt_id": {"$type": "string", "$ne": ""},
             "provider_envelope_id": {"$type": "string", "$ne": ""}}
    # An interrupted attachment still owes a local read. Older lookup-only
    # completions may also predate the record of that read.
    check_provider = enabled(env)
    eligible = [{"local_status": "completed", "provider_completion_evidence": "provider_lookup_only",
                 envelopes.ATTACHMENT_CHECKED: {"$ne": True}},
                {"local_status": {"$in": ["draft", "sent", "viewed", "completed"]}, "provider_completion_evidence": None,
                 envelopes.ATTACHMENT_CHECKED: False}]
    if check_provider:
        eligible.append({"local_status": {"$in": ["sent", "viewed"]}, "provider_completion_evidence": None})
    due = {"$or": [{next_check: None}, {next_check: {"$lte": _now(now).isoformat()}}]}
    selection = {"$and": [{"$or": eligible}, due]}
    projection = {"_id": 0, "id": 1, "barn_id": 1, "provider_envelope_id": 1, "docusign_send.sent.attempt_id": 1,
                  "local_status": 1, "provider_completion_evidence": 1, "provider_status_changed_at": 1,
                  "provider_status_changed_basis": 1,
                  receipts.ENVELOPE_FIELD: 1, receipts.RECEIPTS_FIELD: 1}
    rows = await requests.find({**scope, **selection}, projection).sort(next_check, 1).to_list(limit)
    session = None
    sign_in_failed = False
    for row in rows:
        eid = row["provider_envelope_id"]
        attempt = row["docusign_send"]["sent"]["attempt_id"]
        status = row["local_status"]
        key = {**scope, "id": row["id"], "barn_id": row["barn_id"], "provider_envelope_id": eid,
               "docusign_send.sent.attempt_id": attempt, "local_status": status,
               "provider_completion_evidence": row.get("provider_completion_evidence"),
               "provider_status_changed_at": row.get("provider_status_changed_at")}
        at = _now(now)
        later = (at + timedelta(hours=1)).isoformat()
        claimed = await requests.update_one({**key, **selection}, {"$set": {next_check: later}})
        if not claimed.matched_count:
            continue
        completed_at = None
        if status == "completed" and row.get("provider_status_changed_basis") == gate.CHANGED_AT_BASIS:
            completed_at = row.get("provider_status_changed_at")
        fields = await gate.observed_completion(db, eid, account, lookup_completed_at=completed_at)
        observed = bool(fields)
        if not fields:
            if not check_provider or status not in {"sent", "viewed"}:
                await requests.update_one({**key, next_check: later},
                                          {"$set": {envelopes.ATTACHMENT_CHECKED: True}, "$unset": {next_check: ""}})
                continue
            if sign_in_failed:
                continue
            if session is None:
                try:
                    session = await _within("docusign_sign_in_failed", _session, env)
                except (Transient, Mismatch):
                    sign_in_failed = True
                    continue
            try:
                envelope = await _fetch_within(session, f"/envelopes/{eid}", params={"include": "custom_fields"})
            except (Transient, Mismatch):
                continue  # A failed status read cannot settle the request or consume a copy attempt.
            if not isinstance(envelope, dict) or envelope.get("envelopeId") != eid or envelope.get("status") != "completed":
                continue
            custom = envelope.get("customFields")
            values = custom.get("textCustomFields") if isinstance(custom, dict) else None
            if not isinstance(values, list) or not all(isinstance(field, dict) for field in values):
                continue
            request_ids = [f.get("value") for f in values if f.get("name") == envelopes.REQUEST_ID_FIELD]
            attempts = [f.get("value") for f in values if f.get("name") == envelopes.ATTEMPT_ID_FIELD]
            if request_ids != [row["id"]] or attempts != [attempt]:
                continue
            fields = {"status": "completed", "local_status": "completed", "provider_status": "completed",
                      "provider_completion_evidence": "provider_lookup_only"}
            changed = gate.envelope_status_time(envelope, "completed")
            fields.update(provider_status_changed_at=changed, provider_status_changed_basis=gate.CHANGED_AT_BASIS if changed else None,
                          provider_event_at=changed or at.isoformat())

        # A lookup that progresses the request still leaves one local check
        # for a completion saved while that lookup was in progress.
        fields.update({envelopes.ATTACHMENT_CHECKED: observed, "updated_at": at.isoformat()})
        update = recovered_completion_update(fields, eid, at.isoformat(), env=env)
        completed = await requests.find_one_and_update(
            {**key, next_check: later}, [*update, {"$unset": next_check}],
            projection={**projection, receipts.PENDING_SIGNED: 1}, return_document=ReturnDocument.AFTER)
        if completed:
            await receipts.record_receipt(db, DOCUMENT_REQUESTS_COLLECTION, completed,
                                          local_status="completed", now=at.isoformat())


async def retry_due(db, *, env: Optional[Mapping[str, str]] = None, now: Optional[datetime] = None,
                    limit: int = RETRY_LIMIT) -> Dict[str, int]:
    """The hourly retry, at most ``limit`` a pass, in this order (review at c74c9382): pending copies whose time has
    come, oldest first; final copies whose follow-up has not run, past any backoff (F1b); then completed envelopes EquineSync sent that
    were never marked (a mark that failed with no event resent, and those completed before the switch went on), oldest
    first. Spare capacity can reconcile attached dated boarding offers for the next copy sweep.
    Receipt-only recovery needs no copy checks or provider session. Says how many copies were selected, how many checks ran, how many results could
    not be recorded, how many waited for the next pass, and the states reached (CodeRabbit on #1668: a copy another
    check holds is selected, not checked)."""
    counts = {"selected": 0, "ran": 0, "unrecorded": 0, "deferred": 0, "followed_up": 0, "follow_up_failed": 0,
              VERIFIED: 0, PENDING: 0, FAILED: 0, MISMATCH: 0}
    from core import agreement_text_receipts as receipts
    at = _now(now)
    if not enabled(env):
        await receipts.retry_recovered_signed(db, DOCUMENT_REQUESTS_COLLECTION, now=at, limit=limit)
        if limit > 0 and comms_features.enabled(comms_features.SIGNATURE_WEBHOOK_GATE, env):
            await _reconcile_attached_boarding(db, env=env, now=now, limit=limit)
        return counts
    requests_ = db[DOCUMENT_REQUESTS_COLLECTION]
    pending = requests_.find({f"{FIELD}.state": PENDING, f"{FIELD}.next_at": {"$lte": at.isoformat()}})
    rows = await pending.sort(f"{FIELD}.next_at", 1).to_list(limit)
    # A selected row can finish between reads. Exclude it before the next
    # phase applies its remaining limit so another due copy gets that slot.
    if len(rows) < limit:
        follow_ups = requests_.find({
            "_id": {"$nin": [r["_id"] for r in rows]}, f"{FIELD}.state": {"$in": list(FINAL)},
            "local_status": {"$ne": "voided"},   # nothing waits on an adult's change staff ended (agreement_amendments)
            f"{FIELD}.{FOLLOWED_UP}": {"$exists": False},
            "$or": [{f"{FIELD}.follow_up_next_at": {"$exists": False}}, {f"{FIELD}.follow_up_next_at": {"$lte": at.isoformat()}}],
        })
        rows += await follow_ups.sort([(f"{FIELD}.follow_up_next_at", 1), ("updated_at", 1)]).to_list(limit - len(rows))
    if len(rows) < limit:
        unmarked = requests_.find({
            "_id": {"$nin": [r["_id"] for r in rows]}, "local_status": "completed", "docusign_send.state": "sent",
            "provider_envelope_id": {"$nin": [None, ""]}, f"{FIELD}.state": {"$exists": False},
        })
        rows += await unmarked.sort("updated_at", 1).to_list(limit - len(rows))
    counts["selected"] = len(rows)
    spare = limit - len(rows)
    for done, row in enumerate(rows, start=1):
        report: Dict[str, bool] = {}
        # Each check takes its own time (None in production), so a long pass never claims with a time already past.
        state = await fetch_and_verify(db, row, env=env, now=now, report=report)
        counts["ran"] += bool(report.get("ran"))
        counts["unrecorded"] += bool(report.get("unrecorded"))
        counts["followed_up"] += bool(report.get("followed_up"))
        counts["follow_up_failed"] += bool(report.get("follow_up_failed"))
        if state in counts:
            counts[state] += 1
        if report.get("store_timed_out"):
            # Its write may still hold one of the shared workers the store writes on: the rest wait for the next
            # pass rather than pile more up (review at 8a08740d), and the count says so (review at 460b6703).
            counts["deferred"] = len(rows) - done
            spare = 0
            break
    # A verified copy has no remaining custody tries. Its optional term
    # work gets its own bounded pass even when the ordinary queue is full.
    due_terms = await requests_.find({f"{FIELD}.state": VERIFIED, f"{TERM_PENDING}.next_at": {"$lte": at.isoformat()}},
                                     {"_id": 0}).sort(f"{TERM_PENDING}.next_at", 1).to_list(limit)
    for row in due_terms:
        try:
            await _settle_boarding_proof(db, row, row["docusign_send"]["pending_boarding_proof"], now=now)
        except Exception:
            logger.warning("boarding proof result could not be recorded for request %s", row["id"])
            counts["unrecorded"] += 1
    await receipts.retry_recovered_signed(db, DOCUMENT_REQUESTS_COLLECTION, now=at, limit=limit)
    if spare > 0:
        await _reconcile_attached_boarding(db, env=env, now=now, limit=spare)
    return counts
