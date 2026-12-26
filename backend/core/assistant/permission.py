"""A person's permission for Stead to send their questions to its AI provider (FD-2026-12-18-01, step 1d-2).

Before an account's first question the chat shows ``NOTICE`` and asks. The answer is kept once for the account, so it
holds in every barn and on every device, and the chat route refuses a question without one (routes/assistant_chat).
Apple's App Review Guidelines ask for each part: 5.1.2(i), say that personal data goes to a third party's AI and get
explicit permission first; 5.1.1(ii), an easy way to withdraw it, which the open chat has.

The record is one field on the person's user row: the notice's version, when they allowed it and, once withdrawn,
when. Only the current version counts, so new words ask everyone again, and a record that can't be read counts as
none. The row holds the latest answer; the audit log is the history, shown to platform readers and not to a barn
(core/audit_barn_view.ROWS_HIDDEN_FROM_BARN). It is a secret field (core/helpers.USER_SECRET_FIELDS): the chat's own
routes say where the person stands, and their account export returns the record. Deletion keeps it, as it keeps the
other consent records (core/account_lifecycle.DELETION_PREVIEW).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

FIELD = "assistant_permission"

# The words and their version change together (a test pins one to the other). A new kind of record sent to the
# provider that the first paragraph does not cover, or another provider, is a new version (a test pins the tools too).
VERSION = "2026-12-21"
NOTICE = (
    "Stead's answers come from Anthropic, an AI company. To answer you, EquineSync sends Anthropic your question, the "
    "earlier messages in the open chat, your barn's date and time zone, and the records it reads for the answer, such "
    "as a horse's feed plan or a day's lessons. A lesson can name its trainer and an adult rider.",
    "Anthropic uses them to answer you. It doesn't train its AI on them, and doesn't keep them unless the law "
    "requires it or to stop misuse. Lessons with a young rider are left out, and names we recognize as a young "
    "rider's are replaced, before anything is sent.",
    "You're asked once for your account, and again if this notice changes. To take your permission back, choose "
    "Withdraw Permission in this chat. After that, none of your questions go to Anthropic until you allow it again.",
)

NEEDED = "Allow your questions to go to Anthropic before you ask."
NEEDED_CODE = "assistant_permission_needed"
CHANGED = "This notice has changed. Please read it again."
CHANGED_ELSEWHERE = "Your permission was changed somewhere else. Please try again."


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def given(user: Optional[Mapping[str, Any]]) -> bool:
    """True only for a record of the current notice, allowed and not withdrawn."""
    held = (user or {}).get(FIELD)
    return (isinstance(held, Mapping) and held.get("version") == VERSION
            and isinstance(held.get("allowed_at"), str) and bool(held["allowed_at"])
            and held.get("withdrawn_at") is None)


def status(user: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """What the chat needs: whether it may ask, and the notice. The notice comes either way, so a chat whose permission
    was withdrawn on another device can show it without a second read."""
    return {"given": given(user), "version": VERSION, "notice": list(NOTICE)}


def record(at: str) -> Dict[str, Any]:
    """Permission given at ``at``: the route has checked that the notice shown was this version."""
    return {"version": VERSION, "allowed_at": at, "withdrawn_at": None}


async def still_given(db, user_id: str) -> bool:
    """``given`` read again from the database: asked before each request to the provider (core/assistant/chat), so a
    withdrawal while a question is being answered stops what would have been sent next."""
    return given(await db.users.find_one({"id": user_id}, {"_id": 0, FIELD: 1}))


async def allow(db, user: Mapping[str, Any], held: Mapping[str, Any]) -> bool:
    """Store ``held`` if the account still has the record ``user`` was read with. False when it has changed since: a
    slow answer never writes over a withdrawal made after it."""
    done = await db.users.update_one({"id": user["id"], FIELD: user.get(FIELD)}, {"$set": {FIELD: dict(held)}})
    return done.matched_count == 1


async def withdraw(db, user_id: str, at: str) -> bool:
    """Withdraw what the account holds, whatever its version. True when there was something to withdraw: a second
    withdrawal keeps the first one's time."""
    done = await db.users.update_one(
        {"id": user_id, f"{FIELD}.allowed_at": {"$exists": True}, f"{FIELD}.withdrawn_at": None},
        {"$set": {f"{FIELD}.withdrawn_at": at}})
    return done.modified_count == 1
