"""FF-31-R008: the words shown before a document is removed stay true of the code.

frontend/src/lib/documentRemoval.js says removed documents are kept "at least 30 days" and that a link "may still
work for up to 15 minutes". Both come from backend constants; if either changes, this fails so the copy is changed with
it. A share link the API serves stops as soon as the document is removed (test_document_removal_links.py), so the copy
never says a link "keeps working". It also never promises a deletion date while the retention job may be in dry run."""
from __future__ import annotations

import pathlib

from core import horse_documents, provider_documents, retention

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "frontend" / "src" / "lib" / "documentRemoval.js").read_text(encoding="utf-8")
# Only the words people read: the DOCUMENT_REMOVAL_NOTICE array and the removedToast text, not the file's comments
# (which repeat the facts and would satisfy a check on their own).
_START = SOURCE.index("export const DOCUMENT_REMOVAL_NOTICE = [")
COPY = SOURCE[_START:SOURCE.index("];", _START)] + SOURCE[SOURCE.index("export const removedToast"):]
assert "//" not in COPY, "a comment inside the notice would count as copy"


def test_the_retention_period_in_the_copy_is_the_code_s():
    assert retention.SOFT_DELETE_RECOVERY_DAYS == 30
    assert "at least 30 days" in COPY


def test_the_link_lifetime_in_the_copy_is_the_code_s():
    assert horse_documents.READ_TTL_MINUTES == provider_documents.READ_TTL_MINUTES == 15
    # FF-31-R008 C4: "may": a signed link works until it expires, an API share link stops at once.
    assert "may still work for up to 15 minutes" in COPY
    assert "keeps working" not in COPY


def test_the_copy_promises_no_deletion_date_or_recovery():
    lowered = COPY.lower()
    for promise in ("deleted after 30 days", "permanently deleted", "can be recovered", "contact support", "undo"):
        assert promise not in lowered, promise
