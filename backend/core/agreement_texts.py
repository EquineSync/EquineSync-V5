"""Stored agreement template text as immutable, hashed versions (FF-30-R012).

Founder decision 27 Oct 2026 (row 17): each agreement template's text is
stored in EquineSync as an immutable version with a hash, and the version
each signer saw is recorded. DocuSign stays the signing service.

A version row is ``{id, template_id, barn_id, version, text, sha256,
created_by, created_at}`` plus the template's document type and DocuSign
template id when it was added. Rows are inserted and never updated or
deleted: changing the text means adding the next version. ``sha256`` is the
SHA-256 of the exact UTF-8 text; ``record_sha256`` covers the whole row
(barn, template, version number, text hash and authorship), so a row moved
to another barn or template or renumbered also fails. Every read recomputes
both; a row that fails is never served as agreement text.

The hashes are not keyed: they catch a changed or partly changed row, not a
deliberate rewrite of a row and its hashes together. The stronger anchor is
the version id and hash each document request records when it is sent and
signed (core/agreement_text_receipts.py), which an edit to this collection
does not reach.

If a version ever fails, the template is refused until a new version is
added that names the failed one it supersedes; the template is never stuck.

The text is the barn's own copy of what it sends for signature. EquineSync
cannot read the DocuSign template, so it does not prove the two match; the
version records which provider template it was added against.

Behind ``AI_FEATURES=agreement_explanation`` (off unless named).
"""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pymongo.errors import DuplicateKeyError

COLLECTION = "agreement_text_versions"
MAX_TEXT_CHARS = 200_000
SUMMARY_FIELDS = ("id", "template_id", "barn_id", "version", "sha256", "text_length", "document_type",
                  "provider_template_id", "created_by", "created_at", "supersedes_failed_version_id")
RECORD_FIELDS = ("id", "template_id", "barn_id", "version", "sha256", "text_length", "document_type",
                 "provider_template_id", "created_by", "created_at", "supersedes_failed_version_id")

_indexed: set = set()
# Version numbers above this are tampering, never a number the next version could reach.
VERSION_CEILING = 10 ** 9


class AgreementTextError(Exception):
    """A refusal with a stable code; routes map it to an HTTP status."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def enabled() -> bool:
    from core import ai_features
    return ai_features.enabled(ai_features.AGREEMENT_EXPLANATION)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def record_sha256(row: Dict[str, Any]) -> str:
    """SHA-256 of the row's identity and text hash, canonical JSON."""
    fields = {key: row.get(key) for key in RECORD_FIELDS}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


async def ensure_indexes(db) -> None:
    # The unique (template_id, version) pair is what makes two concurrent
    # additions unable to both become version N.
    await db[COLLECTION].create_index("id", unique=True)
    await db[COLLECTION].create_index([("template_id", 1), ("version", 1)], unique=True)
    await db[COLLECTION].create_index([("barn_id", 1), ("template_id", 1), ("version", -1)])
    _indexed.add(db.name)


def intact(row: Optional[Dict[str, Any]], *, barn_id: Optional[str] = None) -> bool:
    """Both hashes match, the version is a number, and (when given) the barn is right."""
    row = row or {}
    text = row.get("text")
    if barn_id is not None and row.get("barn_id") != barn_id:
        return False
    if not isinstance(row.get("version"), int) or isinstance(row.get("version"), bool):
        return False
    try:
        return (isinstance(text, str) and sha256_text(text) == row.get("sha256")
                and record_sha256(row) == row.get("record_sha256"))
    except (TypeError, ValueError, UnicodeEncodeError):
        # A field tampered to something JSON cannot hold is a failed check, not a crash.
        return False


def verified(row: Dict[str, Any], *, barn_id: Optional[str] = None) -> Dict[str, Any]:
    """The row itself when it passes intact(); otherwise a refusal."""
    if not intact(row, barn_id=barn_id):
        raise AgreementTextError("agreement_text_integrity_failed",
                                 "This stored agreement text does not match its recorded hash and cannot be used.")
    return row


def _plain(value):
    """A field as plain JSON; a tampered field of another type is shown as text."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)  # NaN and infinity are not JSON
    return value if value is None or isinstance(value, (str, int, float, bool)) else str(value)


def summary(row: Dict[str, Any]) -> Dict[str, Any]:
    """A version without its text, with the hash check result."""
    return {**{key: _plain(row.get(key)) for key in SUMMARY_FIELDS}, "hash_verified": intact(row)}


def reference(row: Dict[str, Any]) -> Dict[str, Any]:
    """What a request or an explanation records about the version it used."""
    return {"version_id": row["id"], "template_id": row["template_id"], "version": row["version"],
            "sha256": row["sha256"]}


async def history(db, *, barn_id: str, template_id: str) -> Dict[str, Any]:
    """This barn's versions without text, the latest version number an author
    must state, and the ids of versions that fail their check and must be
    superseded before the template can be used."""
    chain = await _chain(db, barn_id=barn_id, template_id=template_id)
    mine = [row for row in chain["rows"] if row.get("barn_id") == barn_id]
    mine.sort(key=lambda row: (_number(row.get("version")) is None, -(_number(row.get("version")) or 0)))
    return {"versions": [summary(row) for row in mine], "latest_version": chain["latest_number"],
            "failing_version_ids": sorted(str(row.get("id")) for row in chain["failed"])}


def _number(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _numeric_floor(value) -> Optional[int]:
    """Any stored number, rounded up, for keeping the next version clear of it.

    The unique index compares numbers by value (3.0 and Decimal128("3") clash
    with 3), so every numeric type counts here, while intact() accepts ints only.
    """
    if isinstance(value, bool):
        return None
    if hasattr(value, "to_decimal"):  # bson Decimal128
        value = value.to_decimal()
    try:
        number = math.ceil(value)
    except (TypeError, ValueError, OverflowError, ArithmeticError):
        return None
    return number if -VERSION_CEILING <= number <= VERSION_CEILING else None


async def _chain(db, *, barn_id: str, template_id: str) -> Dict[str, Any]:
    """Every row of a template, read as one history.

    The newest version is the highest-numbered row that passes its check. The
    history is unhealthy while any row fails its check (wrong barn, changed
    text or fields, a version that is not a number) unless a later row that
    passes names it in ``supersedes_failed_version_id``. Rows are found by
    template alone, and no field of a row decides which row is checked, so a
    tampered version number cannot hide a row or make an older one newest.
    The next version is numbered above every number already stored, so it
    cannot collide with the unique index.
    """
    rows = await db[COLLECTION].find({"template_id": template_id}, {"_id": 0}).to_list(None)
    good = [r for r in rows if intact(r, barn_id=barn_id)]
    good_ids = {id(r) for r in good}
    cleared = {r.get("supersedes_failed_version_id") for r in good} - {None}
    failed = [r for r in rows if id(r) not in good_ids and r.get("id") not in cleared]
    numbers = [n for n in (_numeric_floor(r.get("version")) for r in rows) if n is not None]
    top = max([*numbers, len(rows)], default=0)
    newest = max(good, key=lambda r: r["version"]) if good else None
    return {"rows": rows, "newest": newest, "failed": failed, "latest_number": top}


async def latest(db, *, barn_id: str, template_id: str) -> Optional[Dict[str, Any]]:
    """The newest version, verified. None when the template has no stored text.

    Refused while any version of the template fails its check and has not
    been superseded: an older text is never offered in place of one that
    fails, because it is not what the barn last said it sends.
    """
    chain = await _chain(db, barn_id=barn_id, template_id=template_id)
    if not chain["rows"]:
        return None
    if chain["failed"] or chain["newest"] is None:
        raise AgreementTextError("agreement_text_integrity_failed",
                                 "A stored version of this agreement text fails its check and cannot be used.")
    return chain["newest"]


async def get(db, *, barn_id: str, version_id: str) -> Optional[Dict[str, Any]]:
    """One version, verified. None when it does not exist in this barn."""
    row = await db[COLLECTION].find_one({"barn_id": barn_id, "id": version_id}, {"_id": 0})
    return verified(row, barn_id=barn_id) if row else None


async def add_version(db, *, template: Dict[str, Any], text: str, created_by: str,
                      expected_latest_version: int,
                      supersede_failed_version_id: Optional[str] = None) -> Dict[str, Any]:
    """Insert the next version of a template's text.

    ``expected_latest_version`` is the latest version number the author was
    shown (0 for none), so a second author's addition is never silently
    stacked on a text they did not see. While a version fails its check, the
    author must name one failing version in ``supersede_failed_version_id``;
    each addition supersedes one. Naming a version that has not failed is
    refused.
    """
    if db.name not in _indexed:
        await ensure_indexes(db)
    if not isinstance(text, str) or not text.strip():
        raise AgreementTextError("agreement_text_empty", "Agreement text is required.")
    if len(text) > MAX_TEXT_CHARS:
        raise AgreementTextError("agreement_text_too_long", f"Agreement text is limited to {MAX_TEXT_CHARS} characters.")
    try:
        digest = sha256_text(text)
    except UnicodeEncodeError as exc:
        raise AgreementTextError("agreement_text_invalid", "Agreement text contains characters that cannot be stored.") from exc
    if template.get("status") == "archived":
        raise AgreementTextError("template_archived", "An archived template cannot take new agreement text.")
    barn_id, template_id = template["barn_id"], template["id"]
    chain = await _chain(db, barn_id=barn_id, template_id=template_id)
    current_version = chain["latest_number"]
    if expected_latest_version != current_version:
        raise AgreementTextError("agreement_text_changed",
                                 f"The latest stored version is {current_version}. Review it before adding another.")
    failing_ids = {r.get("id") for r in chain["failed"]}
    if failing_ids and supersede_failed_version_id not in failing_ids:
        raise AgreementTextError("agreement_text_integrity_failed",
                                 "A stored version fails its check. Name it to supersede it.")
    if not failing_ids and supersede_failed_version_id is not None:
        raise AgreementTextError("agreement_text_not_failed", "Only a version that fails its check can be superseded.")
    newest = chain["newest"]
    if not failing_ids and newest and newest["sha256"] == digest:
        raise AgreementTextError("agreement_text_unchanged", "This text is identical to the latest stored version.")
    row = {
        "id": f"agr_txt_{uuid.uuid4().hex}",
        "template_id": template_id,
        "barn_id": barn_id,
        "version": current_version + 1,
        "text": text,
        "sha256": digest,
        "text_length": len(text),
        "document_type": template.get("document_type"),
        "provider_template_id": template.get("provider_template_id"),
        "created_by": created_by,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "supersedes_failed_version_id": supersede_failed_version_id if failing_ids else None,
    }
    row["record_sha256"] = record_sha256(row)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError as exc:
        raise AgreementTextError("agreement_text_changed",
                                 "Another version was added at the same time. Review it before adding another.") from exc
    return row
