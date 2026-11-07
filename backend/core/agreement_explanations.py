"""Agreement explanation: a cited review aid, not legal advice (FF-30-R012).

Founder decision 27 Oct 2026 (row 17): "The AI explanation cites the stored
version and is labelled as a review aid, not legal advice."

The reader picks one stored agreement text version (core/agreement_texts.py)
and states the hash they were shown. The server re-verifies the stored hash,
splits the stored text into numbered paragraphs and sends only those, with
the reader's optional question, to the existing draft-job pipeline. Each
proposed point must cite the paragraph ids it explains; a point citing
nothing stored is dropped and counted. Every answer names the version (id,
number and hash), quotes the cited paragraphs from the stored text, and
carries the label "A review aid, not legal advice".

It refuses rather than guesses: no stored version, a version whose text no
longer matches its hash, or a hash other than the one the reader saw means
no explanation, and nothing is sent to the provider. Reading an explanation
re-verifies the version and checks that the explained paragraphs are still
that version's text.

It decides nothing: it is not acceptance, a signature, consent, an
amendment, a waiver, legal advice or a legal interpretation, and it writes
nothing outside the reader's private AI job. Readers are the barn's document
managers, and any signer who is a party (subject, guardian or required
signer) to a request whose envelope carried that version
(core/agreement_text_receipts.py), when their role is admitted to AI
drafting. Founder decision 28 Oct 2026: parents and riders get explanations
only if they are admitted to AI drafting; a role admitted later is covered
without a change here.

Behind ``AI_FEATURES=agreement_explanation``; generation also needs the AI
provider.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core import agreement_texts as texts, barn_scope
from core.agreement_text_receipts import ENVELOPE_FIELD
from core.ai_minor_names import barn_minor_names, redactor
from core.ai_workflows import current_actor
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
from core.tenancy import resolve_barn_id

SCHEMA = "agreement-explanation:v1"
SOURCE_TYPE = "agreement_explanation"
OUTPUT = "private_agreement_explanation"
CONTEXT_KEY = "agreement_explanation_context"
LABEL = "A review aid, not legal advice"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
MANAGERS = barn_scope.BARN_MANAGEMENT_ROLES  # routes.document_signatures.DOCUMENT_MANAGER_ROLES
NOT_DECIDED = ("acceptance", "signature", "consent", "amendment", "waiver", "legal_advice", "legal_interpretation")
BOUNDARY = {"review_aid": True, "legal_advice": False, "binding": False, "effects": []}
MAX_SOURCE_CHARS = 15000  # the draft-job source_text limit is 16000
# In lower case these are the document's words, whoever else has that name. A capitalised one is withheld.
DOCUMENT_WORDS = frozenset("""will may shall must can bill case grant lease law mark note page pay rent rule sue term art hope
rose grace joy dawn faith drew frank rich long young white black brown green best day date price fee field hill bell lane
cash stone ward reed""".split())


def enabled() -> bool:
    return texts.enabled()


def fail(message, status=409, code="agreement_explanation_unavailable"):
    raise HTTPException(status, {"code": code, "message": message}, headers=PRIVATE)


def digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unchanged(stored, sent) -> bool:
    """Is a paragraph as sent still the stored one? An older explanation holds no hash, and sent the text as stored."""
    if stored is None:
        return False
    return digest_text(stored) == sent["source_sha256"] if "source_sha256" in sent else stored == sent["text"]


def paragraphs(text: str) -> list[dict]:
    """Numbered paragraphs of the exact stored text, split on blank lines.

    A text with no blank lines is split by line instead, so a clause list
    can still be cited clause by clause. The same text always gives the same
    paragraphs.
    """
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(blocks) == 1:
        blocks = [line.strip() for line in text.splitlines() if line.strip()]
    return [{"id": f"p{n}", "text": block} for n, block in enumerate(blocks, start=1)]


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    version_id: str = Field(min_length=1, max_length=80)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    paragraph_ids: Optional[list[Annotated[str, Field(min_length=2, max_length=12)]]] = Field(default=None, min_length=1, max_length=200)
    question: str = Field(default="", max_length=500)


async def _is_party(db, actor, version_id: str) -> bool:
    # Any request of theirs whose envelope carried this version, whatever its
    # status, as for the owner's own document list (routes/document_signatures).
    user_id = actor.get("id")
    return bool(await db[DOCUMENT_REQUESTS_COLLECTION].find_one({
        "barn_id": resolve_barn_id(actor), f"{ENVELOPE_FIELD}.version_id": version_id,
        "$or": [{"subject_user_id": user_id}, {"guardian_user_ids": user_id}, {"required_signer_user_ids": user_id}],
    }, {"_id": 0, "id": 1}))


async def current_explanation_actor(db, user, version_id):
    """A current AI-admitted reader of this version, or a refusal."""
    if not enabled():
        fail("Agreement explanations are not available.", 404)
    # current_actor admits only roles allowed AI drafting, so a party in any
    # other role (a parent or rider today) is refused before this check.
    actor = await current_actor(db, user)
    role = actor.get("role")
    if role not in MANAGERS and not (version_id and await _is_party(db, actor, version_id)):
        fail("No stored agreement text is available to explain here.", 404)
    return actor


async def stored_version(db, actor, version_id):
    """The verified stored version; never a guess when there is none."""
    try:
        row = await texts.get(db, barn_id=resolve_barn_id(actor), version_id=version_id)
    except texts.AgreementTextError as exc:
        fail("This stored agreement text does not match its recorded hash, so it is not explained.", 409, exc.code)
    if not row:
        fail("No stored agreement text with this id. Nothing is explained without stored text.", 404)
    return row


def _private_projection(job: dict) -> dict:
    """The job without the model's raw output: only cited points are shown."""
    return {k: v for k, v in job.items() if k not in ("draft_result", "raw_result")}


class Explanations:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def _prior(self, actor, request_id):
        identity = "ai_create_" + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor["id"], request_id], separators=(",", ":")).encode()).hexdigest()
        return await self.db.ai_draft_jobs.find_one({"_id": identity, "user_id": actor["id"], "barn_id": resolve_barn_id(actor)}, {"_id": 0})

    async def prepare(self, user, body: Prepare, request):
        from routes.ai_assistant import DraftJobCreateIn, _job_projection
        actor = await current_explanation_actor(self.db, user, body.version_id)
        prior = await self._prior(actor, body.request_id)
        if prior is not None:
            context = prior.get(CONTEXT_KEY) or {}
            # Same version, same hash shown, same paragraphs, same question: anything else is not a resend.
            if prior.get("source_type") != SOURCE_TYPE or context.get("version_id") != body.version_id \
                    or context.get("sha256") != body.sha256 or context.get("question") != body.question \
                    or context.get("selected_paragraph_ids") != body.paragraph_ids:
                fail("That request id belongs to a different explanation.")
            return {"job": _private_projection(_job_projection(prior)), "request_id": body.request_id, "replayed": True}
        row = await stored_version(self.db, actor, body.version_id)
        if row["sha256"] != body.sha256:
            fail("This is not the version you were shown. Reload it before asking for an explanation.")
        available = paragraphs(row["text"])
        by_id = {p["id"]: p for p in available}
        wanted = body.paragraph_ids or [p["id"] for p in available]
        if len(set(wanted)) != len(wanted) or any(key not in by_id for key in wanted):
            fail("Select paragraphs of this stored version.", 422)
        minors = await barn_minor_names(self.db, actor)
        names, clean = redactor(minors, ordinary=DOCUMENT_WORDS), redactor(minors)  # the reader's question is typed
        sent = [{"id": key, "text": names(by_id[key]["text"], None), "source_sha256": digest_text(by_id[key]["text"])} for key in wanted]
        original = {"schema": SCHEMA, "label": LABEL, "version": {**texts.reference(row), "document_type": row.get("document_type")},
                    "paragraphs": sent, "question": clean(body.question, None),
                    "question_author": "The reader; not part of the agreement"}
        text = json.dumps(original, sort_keys=True, ensure_ascii=False)
        if len(text) > MAX_SOURCE_CHARS:
            fail("This agreement is too long to explain at once. Select fewer paragraphs.", 422)
        metadata = {"version_id": row["id"], "sha256": row["sha256"], "request_id": body.request_id,
                    "selected_paragraph_ids": body.paragraph_ids, "question": body.question, "schema": SCHEMA}
        response = await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT, source_text=text,
            prompt=("Explain the numbered agreement paragraphs in plain language for a reader reviewing them. "
                    "Every point cites the paragraph IDs it explains and says only what those paragraphs say. "
                    "Say when a paragraph is unclear. This is a review aid, not legal advice: do not advise, "
                    "predict outcomes, judge enforceability, or accept, sign, amend or waive anything.")),
            request, actor, explanation_context=metadata)
        await current_explanation_actor(self.db, user, body.version_id)
        if isinstance(response, dict) and isinstance(response.get("job"), dict):
            response = {**response, "job": _private_projection(response["job"])}
        return {**response, "request_id": body.request_id, "label": LABEL}

    async def load(self, user, job_id):
        if not enabled():
            fail("Agreement explanations are not available.", 404)
        actor = await current_actor(self.db, user)
        job = await self.db.ai_draft_jobs.find_one({"id": job_id, "user_id": actor["id"], "barn_id": resolve_barn_id(actor),
                                                    "source_type": SOURCE_TYPE}, {"_id": 0})
        if not job or job.get("deleted_at"):
            fail("Explanation not found.", 404)
        actor = await current_explanation_actor(self.db, user, (job.get(CONTEXT_KEY) or {}).get("version_id"))
        return actor, job

    async def read(self, user, job_id):
        from core.ai_original_sources import original_source
        from routes.ai_assistant import _job_projection
        actor, job = await self.load(user, job_id)
        original = json.loads((await original_source(self.db, actor, job_id))["source"]["text"])
        if original.get("schema") != SCHEMA:
            fail("The explanation source could not be verified.")
        cited = original["version"]
        row = await stored_version(self.db, actor, cited["version_id"])
        stored = {p["id"]: p["text"] for p in paragraphs(row["text"])}
        if row["sha256"] != cited["sha256"] or not all(_unchanged(stored.get(p["id"]), p) for p in original["paragraphs"]):
            fail("The explained text no longer matches the stored version, so the explanation is not shown.")
        allowed = {p["id"]: stored[p["id"]] for p in original["paragraphs"]}  # the stored words: what was sent may be masked
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE) or {}
        points, dropped = [], 0
        for point in raw.get("points", []):
            ids = list(dict.fromkeys(point.get("paragraph_ids") or []))
            if not ids or any(key not in allowed for key in ids):
                dropped += 1
                continue
            points.append({"text": point.get("text"), "paragraph_ids": ids,
                           "quotes": [{"id": key, "text": allowed[key]} for key in ids],
                           "unclear": point.get("unclear") or []})
        await current_explanation_actor(self.db, user, cited["version_id"])
        return {"label": LABEL, **BOUNDARY, "not_decided": list(NOT_DECIDED),
                "cites": {**texts.reference(row), "document_type": row.get("document_type"), "hash_verified": True},
                "question": original.get("question") or "",
                # Only cited points leave the server; uncited model text stays in the private job.
                "explanation": {"points": points, "dropped_uncited_points": dropped},
                "job": _private_projection(_job_projection(job)), "request_id": (job.get(CONTEXT_KEY) or {}).get("request_id"),
                "effect": "private_review_only"}

    async def receipt(self, user, request_id):
        if not enabled():
            fail("Agreement explanations are not available.", 404)
        actor = await current_actor(self.db, user)
        job = await self._prior(actor, request_id)
        if not job or job.get("source_type") != SOURCE_TYPE:
            fail("The explanation receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(actor, job["id"])
