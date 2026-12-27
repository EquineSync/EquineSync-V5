"""Current principals and scoped party authority for planning estimates."""
import base64
import hashlib
import json
from datetime import date, datetime
from unicodedata import category, normalize

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from core import minor_safety as ms, training_event_guardians as guardians
from core import training_events as te
from core.account_context import fallback_membership_for_user, normalize_memberships_for_user
from core.active_barn import apply_active_barn
from core.barn_members import person_is_current
from core.billing_access import birthdate_conflicts_with_adult
from core.config import JWT_SECRET
from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
from core.rider_access import adult_on_every_record, is_live_record, minor_status_for_rider_fields
from core.student_contact_authority import fence
from core.tenancy import resolve_barn_id

_CHOICES = Fernet(base64.urlsafe_b64encode(hashlib.sha256(
    ("event-estimate-choice-v1:" + JWT_SECRET).encode()).digest()))
PERSON_FIELDS = {k: 1 for k in ("id", "role", "barn_id", "workspace", "status", "account_status", "role_status",
    "disabled", "deleted_at", "archived_at", "reactivated_at", "student_profile_id", "minor_status", "birthdate",
    "age", "full_name")}


def unavailable():
    raise HTTPException(404, "Estimate review unavailable.")


def changed():
    raise HTTPException(409, "This assignment or estimate changed. Check its current status.")


async def limited(cursor, maximum=100):
    rows = await cursor.to_list(maximum + 1)
    if len(rows) > maximum:
        unavailable()
    return rows


async def one(db, collection, query, projection=None):
    rows = await db[collection].find(query, projection).to_list(2)
    if len(rows) != 1:
        unavailable()
    return rows[0]


def label_key(value):
    text = normalize("NFKC", value)
    return " ".join("".join(ch for ch in text if category(ch) != "Cf").split()).casefold()


def public_label(value, fallback, identity):
    key = label_key(value) if isinstance(value, str) else ""
    return value if key and "@" not in key and key != label_key(identity) else fallback


def display_name(person):
    return public_label(person.get("full_name"), "Named adult", person["id"])


def recorded_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (TypeError, ValueError):
        pass
    unavailable()


def choice(context, person, proof):
    token = _CHOICES.encrypt(json.dumps([context, person["id"], proof]).encode()).decode()
    return {"display_name": display_name(person), "choice_id": token}


def open_choice(raw):
    try:
        if not isinstance(raw, str) or len(raw) > 4096:
            unavailable()
        return json.loads(_CHOICES.decrypt(raw.encode(), ttl=900))
    except (ValueError, InvalidToken):
        unavailable()


class Authority:
    """One operation's source rows, read in its snapshot and fenced on a new write."""
    def __init__(self, db, barn):
        self.db = db
        self.barn = barn
        self.rows = {}
        self.people = {}

    def remember(self, collection, row):
        self.rows[collection, row["_id"]] = row
        return row

    async def lock(self):
        for (collection, _), row in self.rows.items():
            await fence(self.db, collection, row)

    async def adult(self, uid):
        if uid in self.people:
            return self.people[uid]
        person = await one(self.db, "users", {"id": uid}, PERSON_FIELDS)
        ended = {"disabled", "deleted", "suspended", "archived", "inactive", "revoked", "closed"}
        if (not person_is_current(person) or person.get("disabled") or not is_live_record(person)
                or str(person.get("role_status") or "active").strip().lower() != "active"
                or any(str(person.get(k) or "").lower() in ended for k in ("status", "account_status"))):
            unavailable()
        memberships = await limited(self.db.account_memberships.find({"user_id": uid}))
        scoped = {**person, "barn_id": resolve_barn_id(person)}
        try:
            await apply_active_barn(self.db, scoped, self.barn)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
            unavailable()
        current = [m for m in normalize_memberships_for_user(
            memberships or [fallback_membership_for_user(person)], person)
            if m.get("account_type") == "facility" and (m.get("barn_id") or m.get("account_id")) == self.barn
            and m.get("membership_status") == "active" and str(m.get("role_status") or "active").strip().lower() == "active"
            and m.get("role") and m["role"] == scoped.get("role") and m.get("id")
            and (not scoped.get("active_membership_id") or m["id"] == scoped["active_membership_id"])]
        if not current:
            unavailable()
        self.remember("users", person)
        membership_proof = []
        for member in current:
            if memberships:
                self.remember("account_memberships", member)
            membership_proof.append([member["id"], member["role"], str(member.get("_id", "")),
                                     member.get("updated_at") if memberships else None])

        profile_links = [{field: uid} for field in _STUDENT_USER_FIELDS]
        sid = person.get("student_profile_id")
        if sid:
            profile_links.append({"id": sid})
        profiles = [p for p in await limited(self.db.student_profiles.find({"$or": profile_links})) if is_live_record(p)]
        if any(not p.get("id") for p in profiles):
            unavailable()
        if sid and len([p for p in profiles if p["id"] == sid]) != 1:
            unavailable()
        rider_links = [{field: uid} for field in _RIDER_USER_FIELDS]
        rider_links.extend({"barn_id": p["barn_id"], "student_profile_id": p["id"]}
                           for p in profiles if p.get("barn_id"))
        riders = [r for r in await limited(self.db.riders.find({"$or": rider_links})) if is_live_record(r)]
        # A rider may be the only link to the corroborating student. Resolve
        # that exact barn/profile and check it alongside directly linked rows.
        linked = {}
        by_id = {p["_id"]: p for p in profiles}
        for rider in riders:
            if rider.get("student_profile_id"):
                key = (rider.get("barn_id"), rider["student_profile_id"])
                if key not in linked:
                    profile = await one(self.db, "student_profiles", {"barn_id": key[0], "id": key[1]})
                    if not is_live_record(profile):
                        unavailable()
                    linked[key] = profile
                    by_id[profile["_id"]] = profile
        if by_id:
            # users.student_profile_id is a global account-side self link. Across
            # all contributing profiles the only permitted claimant is the
            # candidate's exact user row, already remembered for the write fence.
            profile_ids = [p["id"] for p in by_id.values()]
            owners = await limited(self.db.users.find({"student_profile_id": {"$in": profile_ids}}, {"_id": 1}), 1)
            if owners and owners[0]["_id"] != person["_id"]:
                unavailable()
        evidence = False
        birthdates = set()
        for collection, row in [("users", person), *(("student_profiles", p) for p in by_id.values()),
                                *(("riders", r) for r in riders)]:
            self.remember(collection, row)
            # A rider's own entity id may differ from their account id.
            if collection != "users" and any(row.get(field) not in (None, "", uid)
                    for field in _STUDENT_USER_FIELDS):
                unavailable()
            if birthdate_conflicts_with_adult(row.get("birthdate")):
                unavailable()
            if row.get("birthdate"):
                birthdates.add(recorded_date(row["birthdate"]))
            if row.get("minor_status") not in (None, "", "adult", "unknown"):
                unavailable()
            if not row.get("birthdate") and row.get("age") is not None:
                if minor_status_for_rider_fields(row["age"], None) != "adult":
                    unavailable()
            if collection == "riders":
                recorded = dict(row)
                if row.get("student_profile_id"):
                    profile = linked[row.get("barn_id"), row["student_profile_id"]]
                    if not row.get("birthdate") and row.get("age") is None and row.get("minor_status") in (None, "", "unknown"):
                        recorded["minor_status"] = guardians.band(profile)
                if not await adult_on_every_record(self.db, recorded):
                    unavailable()
                evidence = True
            else:
                evidence |= ms.minor_status_for_student(row) == "adult"
        if not evidence or len(birthdates) > 1:
            unavailable()
        result = person, te._digest([str(person["_id"]), person.get("reactivated_at"),
                                    sorted(membership_proof, key=lambda m: m[0])])
        self.people[uid] = result
        return result

    async def party(self, event_id, rider_id):
        barn = await one(self.db, "barns", {"id": self.barn})
        if barn.get("status", "active") != "active":
            unavailable()
        self.remember("barns", barn)
        self.event = await one(self.db, te.EVENTS, {"barn_id": self.barn, "id": event_id, "archived_at": None})
        if self.event["status"] not in (te.OPEN, te.CLOSED):
            unavailable()
        entries = await limited(self.db[te.ENTRIES].find({"event_id": event_id, "barn_id": self.barn,
            "rider_id": rider_id, "state": te.ENTERED, "active": True}, {"id": 1}), 5000)
        self.entries = {entry["id"] for entry in entries}
        if not self.entries:
            unavailable()
        self.rider = self.remember("riders", await one(self.db, "riders", {"barn_id": self.barn, "id": rider_id}))
        if not is_live_record(self.rider):
            unavailable()
        if self.rider.get("student_profile_id"):
            self.student = self.remember("student_profiles", await one(self.db, "student_profiles", {
                "barn_id": self.barn, "id": self.rider["student_profile_id"]}))
            if not is_live_record(self.student):
                unavailable()
        else:
            self.student = await guardians.student_for_rider(self.db, {"barn_id": self.barn}, self.rider)
        dates = {recorded_date(r["birthdate"]) for r in (self.rider, self.student) if r.get("birthdate")}
        if len(dates) > 1:
            unavailable()
        # Some rider rows carry only the identity-linked adult student profile.
        # Supply that positive band where the rider has no independent age facts.
        recorded = dict(self.rider)
        if (not recorded.get("birthdate") and recorded.get("age") is None and
                recorded.get("minor_status") in (None, "", "unknown")):
            recorded["minor_status"] = guardians.band(self.student)
        self.adult_party = await adult_on_every_record(self.db, recorded)
        if not self.adult_party:
            minor_bands = (ms.MINOR_STATUS_UNDER_13, ms.MINOR_STATUS_MINOR_13_TO_17)
            if guardians.band(self.student) not in minor_bands:
                unavailable()
            if any(ms.minor_status_from_birthdate(d) not in minor_bands for d in dates):
                unavailable()
            has_age = self.rider.get("birthdate") or self.rider.get("age") is not None
            age_band = minor_status_for_rider_fields(self.rider.get("age"), self.rider.get("birthdate"))
            if self.rider.get("minor_status") == "adult" or (has_age and age_band not in minor_bands):
                unavailable()
        self.barn_name = barn.get("name") or "Current barn"

    async def guardian(self, uid, workflow, student=None):
        sid = self.student["id"]
        links = await limited(self.db.guardian_links.find({"student_profile_id": sid, "guardian_user_id": uid,
            "barn_id": {"$in": [None, self.barn]}, "status": "active"}), 1)
        if (not links or ms._unreadable_expiry(links[0]) or links[0].get("revoked_at")
                or links[0].get("consent_status") not in (None, "", "granted")):
            unavailable()
        signup = workflow == ms.WORKFLOW_EVENT_SIGNUP
        student_scope = ms.student_workflow_scope(sid, workflow)
        scope = guardians.scope_reference(self.event["id"]) if signup else student_scope
        policy = guardians.POLICY_VERSION if signup else "billing-payment-v1"
        consents = await limited(self.db.guardian_workflow_consents.find({
            "barn_id": self.barn, "student_profile_id": sid, "guardian_user_id": uid, "workflow": workflow,
            "status": "granted", "policy_version": policy,
            "scope_reference": {"$in": [scope, student_scope, ms.workflow_scope(workflow)]}}))
        consents = [c for c in consents if not ms._unreadable_expiry(c) and (
            not c.get("effective_at") or ms._parse_instant(c["effective_at"]) is not None)]
        gate = ms.guardian_minor_workflow_gate(workflow=workflow, students=[student or self.student], guardian_links=links,
            workflow_consents=consents, barn_id=self.barn, guardian_user_ids=[uid], require_guardian_participant=True,
            scope_reference=scope, policy_version=policy, action="estimate_review")
        if gate["decision"] != ms.DECISION_ALLOW:
            unavailable()
        link = self.remember("guardian_links", links[0])
        granted = [self.remember("guardian_workflow_consents", row) for row in consents if row["id"] in gate["consent_ids"]]
        return [link["id"], str(link["_id"]), link.get("version"),
                sorted((r["id"], str(r["_id"]), r.get("version", 1)) for r in granted)]

    async def kept_guardian(self, uid, workflow):
        """A guardian of a rider who is 18 acts for them as before, under the same link and consent check as at 17,
        until the rider has taken over the billing and this guardian pays nothing for them (core.rider_billing)."""
        from core import rider_billing
        if not self.student.get("id") or not await rider_billing.guardian_keeps(self.db, self.barn, self.student, uid):
            unavailable()
        return await self.guardian(uid, workflow, student={**self.student, "minor_status": ms.MINOR_STATUS_MINOR_13_TO_17})

    async def kept_guardians(self):
        """Every guardian of an adult rider who still acts for them (kept_guardian), as payer choices."""
        links = await limited(self.db.guardian_links.find({"student_profile_id": self.student.get("id"),
            "barn_id": {"$in": [self.barn, None]}, "status": "active"}))
        kept = []
        for uid in sorted({link["guardian_user_id"] for link in links if link.get("guardian_user_id")}):
            try:
                await self.kept_guardian(uid, ms.WORKFLOW_PAYMENT)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                continue
            kept.append(uid)
        return kept

    async def proof(self, uid, *, nominator):
        person, membership = await self.adult(uid)
        binding = [membership, str(self.rider["_id"]), self.student.get("id"), str(self.student.get("_id", ""))]
        if self.adult_party:
            if nominator and (not self.rider.get("student_profile_id")
                    or self.student.get("linked_user_id") not in (None, "", uid)
                    or person.get("student_profile_id") not in (None, "", self.student["id"])
                    or not (person.get("student_profile_id") == self.student["id"]
                            or self.student.get("linked_user_id") == uid)):
                binding.append(await self.kept_guardian(uid, ms.WORKFLOW_EVENT_SIGNUP))
        else:
            binding.append(await self.guardian(uid, ms.WORKFLOW_EVENT_SIGNUP if nominator else ms.WORKFLOW_PAYMENT))
        return te._digest(binding)
