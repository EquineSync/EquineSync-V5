"""FC-9. First issue uses the selected facility's reviewed, effective tax source."""
from datetime import date, datetime, timezone
from decimal import Decimal
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import billing_draft_preparation, billing_responsibility, finance_features, invoice_documents
from core.active_barn import strict_membership_reads
from core.tenancy import resolve_barn_id

VERSIONS = "facility_invoice_tax_versions"
EVIDENCE = "facility_tax_exemption_evidence"
LABELS = ("jurisdiction_code", "jurisdiction_label", "category_code", "category_label")
TERMS = (*LABELS, "treatment", "rate_basis_points", "currency")
SUBJECT = ("horse_id", "rider_id", "student_profile_id")
CALCULATION = "facility-single-rate-after-discount-v1"


class Publication(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    expected_barn_id: str | None = Field(None, min_length=1, max_length=128)
    expected_version: int | None = Field(gt=0, strict=True)
    jurisdiction_code: str = Field(min_length=1, max_length=80)
    jurisdiction_label: str = Field(min_length=1, max_length=160)
    category_code: str = Field(min_length=1, max_length=80)
    category_label: str = Field(min_length=1, max_length=160)
    effective_from: date
    effective_through: date
    treatment: Literal["taxable", "zero", "exempt"]
    rate_basis_points: int = Field(ge=0, le=9007199254740991, strict=True)
    currency: Literal["USD"]
    exemption_reference: str | None = Field(None, min_length=1, max_length=128)
    exemption_label: str | None = Field(None, min_length=1, max_length=160)


def enabled():
    return finance_features.enabled(finance_features.FACILITY_INVOICE_TAX_DETAILS)


def hold():
    raise HTTPException(409, {"code": "invoice_tax_review_required",
                              "message": "Tax details are unavailable or have changed. Review the facility tax settings and invoice before issuing."})


def require_enabled():
    if not enabled():
        raise HTTPException(404, "Facility tax settings unavailable")


async def issuer(db, user):
    with strict_membership_reads():
        actor = await billing_draft_preparation.current_adult(db, user)
    billing_responsibility.require_issuer(actor)
    if (actor.get("minor_status") != "adult" or actor["role"] != user.get("role")
            or str(actor.get("role_status") or "active").lower() != "active"):
        raise HTTPException(403, "Current adult facility issuer authority required")
    return actor


async def fence_issuer(db, actor):
    # Publication and issue serialize at this facility. Writes to the exact
    # positive account/membership rows also conflict with concurrent revocations.
    barn = {"id": resolve_barn_id(actor)}
    facility_collection = "barns" if await db.barns.find_one(barn, {"_id": 1}) else "barn"
    targets = [(facility_collection, barn), ("users", {"id": actor["id"]})]
    if actor.get("home_barn_id") != actor["barn_id"]:
        membership = {"user_id": actor["id"], "account_type": "facility", "membership_status": "active"}
        if actor.get("active_membership_id"):
            membership["id"] = actor["active_membership_id"]
        else:
            # apply_active_barn also supports legacy membership rows without an id.
            # Locate the same oldest active row for this facility before fencing it.
            rows = await db.account_memberships.find(membership).sort("_id", 1).to_list(100)
            row = next((r for r in rows if (r.get("barn_id") or r.get("account_id")) == actor["barn_id"]
                        and r.get("source") != "users_mirror"
                        and str(r.get("role_status") or "active").strip().lower() == "active"), None)
            if not row or str(row.get("role") or "").strip() != actor["role"]:
                hold()
            membership["_id"] = row["_id"]
        targets.append(("account_memberships", membership))
    for collection, query in targets:
        result = await db[collection].update_one(query, {"$inc": {"facility_tax_revision": 1}})
        if result.matched_count != 1:
            hold()


async def atomic(db, operation):
    from core.ai_care_handoffs import SessionStore

    async def commit(session):
        return await operation(SessionStore(db, session))

    try:
        async with await db.client.start_session() as session:
            # An insert racing the original command may report E11000 instead
            # of a write conflict. Read its committed receipt in a fresh snapshot.
            for attempt in range(2):
                try:
                    return await session.with_transaction(commit, read_concern=ReadConcern("snapshot"),
                                                          write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
                except DuplicateKeyError:
                    if attempt:
                        raise
    except PyMongoError:
        raise HTTPException(503, "The invoice operation could not be confirmed. Retry the same request.") from None


def scope(actor):
    barn = resolve_barn_id(actor)
    return {"barn_id": barn, "issuer_kind": "facility", "issuer_id": barn}


async def active(db, actor):
    rows = await db[VERSIONS].find({**scope(actor), "status": "active"}).to_list(2)
    if len(rows) > 1:
        hold()
    return rows[0] if rows else None


def public_version(row):
    if row is None:
        return None
    return {k: row[k] for k in ("barn_id", "version", *TERMS, "effective_from", "effective_through",
                                "exemption_label") if k in row}


def valid_period(row, day):
    try:
        start = date.fromisoformat(row["effective_from"])
        end = date.fromisoformat(row["effective_through"])
        return start <= date.fromisoformat(day) <= end
    except (TypeError, ValueError, KeyError):
        return False


def valid_terms(row):
    if row.get("treatment") != "exempt" and any(row.get(k) is not None for k in
            ("exemption_reference", "exemption_evidence", "exemption_label")):
        return False
    rate = row.get("rate_basis_points")
    return (all(isinstance(row.get(k), str) and row[k].strip() for k in LABELS)
            and row.get("currency") == "USD" and type(rate) is int and 0 <= rate <= 9007199254740991
            and (row.get("treatment") == "taxable" and rate > 0
                 or row.get("treatment") in ("zero", "exempt") and rate == 0))


def scoped_evidence(row, evidence):
    return (isinstance(evidence, dict) and isinstance(evidence.get("reference"), str)
            and evidence.get("issuer_kind", "facility") == "facility" and evidence.get("status", "active") == "active"
            and bool(evidence["reference"].strip()) and re.fullmatch("[a-f0-9]{64}", str(evidence.get("digest", "")))
            and all(evidence.get(k) == row[k] for k in ("issuer_id", "barn_id", "jurisdiction_code", "category_code"))
            and bool(evidence.get("payer_user_id")))


async def evidence_by_reference(db, row, reference):
    rows = await db[EVIDENCE].find({**{k: row[k] for k in ("barn_id", "issuer_id", "jurisdiction_code", "category_code")},
                                    "issuer_kind": "facility", "reference": reference, "status": "active"}).to_list(2)
    if len(rows) != 1 or not scoped_evidence(row, rows[0]):
        hold()
    return {k: rows[0].get(k) for k in ("reference", "digest", "issuer_id", "barn_id", "payer_user_id",
            *SUBJECT, "jurisdiction_code", "category_code", "effective_from", "effective_through")}


async def publish(db, user, command):
    require_enabled()

    async def commit(store):
        actor = await issuer(store, user)
        identity = scope(actor)
        if command.expected_barn_id is not None and command.expected_barn_id != identity["barn_id"]:
            raise HTTPException(409, "The selected facility changed. Reopen facility tax settings.")
        key = invoice_documents.digest([identity, actor["id"], command.request_id])
        signature = invoice_documents.digest(command.model_dump(mode="json"))
        previous = await store[VERSIONS].find_one({"_id": key, **identity})
        if previous:
            if previous.get("request_hash") != signature:
                raise HTTPException(409, "This publication request was already used with different details")
            return public_version(previous)
        await fence_issuer(store, actor)
        prior = await active(store, actor)
        if (prior["version"] if prior else None) != command.expected_version:
            raise HTTPException(409, "The tax version changed. Reopen facility tax settings.")
        row = {**command.model_dump(mode="json", exclude={"request_id", "expected_version", "expected_barn_id", "exemption_reference"},
                                    exclude_none=True), **identity}
        if not valid_terms(row) or command.effective_from > command.effective_through:
            hold()
        if command.treatment == "exempt":
            if not command.exemption_reference or not command.exemption_label:
                hold()
            evidence = await evidence_by_reference(store, row, command.exemption_reference)
            if not all(valid_period(evidence, row[k]) for k in ("effective_from", "effective_through")):
                hold()
            row["exemption_evidence"] = evidence
            row["exemption_reference"] = command.exemption_reference
        elif command.exemption_reference or command.exemption_label:
            hold()
        if prior:
            await store[VERSIONS].update_one({"_id": prior["_id"], "status": "active"}, {"$set": {"status": "superseded"}})
        row.update(_id=key, id=key, version=(command.expected_version or 0) + 1,
                   status="active", approved_by_user_id=actor["id"], approved_by_role=actor["role"],
                   approved_at=datetime.now(timezone.utc).isoformat(), request_hash=signature)
        await store[VERSIONS].insert_one(row)
        return public_version(row)

    return await atomic(db, commit)


def supports_single_rate(line):
    if not isinstance(line, dict) or "amount" not in line or line.get("currency", "USD") != "USD":
        return False
    overrides = {"tax", "taxable", "exempt", "exemption", "category_code", "rate_basis_points", "treatment"}
    return not any(key in overrides or key.startswith(("tax_", "exemption_", "jurisdiction_")) for key in line)


def cents(value):
    return int(Decimal(str(value)) * 100)


async def review(db, actor, invoice, compute_money):
    row = await active(db, actor)
    day = invoice.get("issue_date")
    if (not row or not valid_terms(row) or not valid_period(row, day) or not row.get("id")
            or type(row.get("version")) is not int or row["version"] < 1 or not row.get("approved_by_user_id")
            or row.get("approved_by_role") not in billing_responsibility.ISSUER_ROLES or not row.get("approved_at")
            or invoice.get("currency", "USD") != row["currency"]):
        hold()
    items = invoice.get("items")
    if not isinstance(items, list) or not items or not all(supports_single_rate(line) for line in items):
        hold()
    details = {k: row[k] for k in TERMS}
    evidence = None
    if row["treatment"] == "exempt":
        evidence = row.get("exemption_evidence")
        if row.get("exemption_reference") and await evidence_by_reference(db, row, row["exemption_reference"]) != evidence:
            hold()
        if (not scoped_evidence(row, evidence) or not valid_period(evidence, day)
                or evidence["payer_user_id"] != invoice.get("owner_id")
                or any(evidence.get(k) != invoice.get(k) for k in SUBJECT)
                or not isinstance(row.get("exemption_label"), str) or not row["exemption_label"].strip()):
            hold()
        details["exemption_label"] = row["exemption_label"]
    subtotal, discount, rate, tax, total = compute_money(items, invoice.get("discount"), row["rate_basis_points"] / 100)
    details.update(taxable_base_cents=0 if evidence else cents(subtotal) - cents(discount),
                   tax_cents=cents(tax), total_cents=cents(total))
    fields = ("id", "owner_id", *SUBJECT, "payer_assignment_id", "payer_assignment_version", "billing_agreement_id",
              "issue_date", "due_date", "notes", "items", "service_from", "service_through", "status",
              "draft_source_version", "guardian_guard_scope_reference", "guardian_state_token", "billing_policy_version")
    provenance = {**scope(actor), "actor_role": actor["role"], "actor_id": actor["id"],
                  "authority_membership_id": actor.get("active_membership_id"), "source_id": row["id"],
                  "source_version": row["version"], "source_approved_at": row["approved_at"],
                  "source_approved_by": row["approved_by_user_id"], "source_approved_role": row["approved_by_role"],
                  "calculation_version": CALCULATION,
                  "effective_from": row["effective_from"], "effective_through": row["effective_through"]}
    if evidence:
        provenance.update(exemption_reference=evidence["reference"], exemption_digest=evidence["digest"])
    version = invoice_documents.digest([provenance, {k: invoice.get(k) for k in fields}, discount, subtotal, details])
    provenance["review_version"] = version
    money = dict(subtotal=subtotal, discount=discount, tax_rate=rate, tax_amount=tax, total=total, tax_details=details)
    return money, provenance
