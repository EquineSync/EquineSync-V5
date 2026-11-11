"""The dispute store's row contract, as one check every writer calls (FF-34-R005; agreed with
Providers, 1 Nov 2026).

core/dispute_cases.py (Providers) owns the store and states its contract in its docstring:
``id``, ``kind``, ``status``, ``version`` (int), ``opened_by``, ``respondent_user_id``, ``links``
(list of {type, id, verified, asserted_by}) and the append-only lists ``evidence``,
``responses``, ``information_requests``, ``events``. Finance's writers (chargebacks, and
barn/trainer invoice disputes) call ``validate_row`` before every insert; Providers wires its own
writer through it in a follow-up of its own. The kinds and link types are read from
core/dispute_cases.py, so there is one list.
"""
from __future__ import annotations

from typing import Any, Dict

# ``source`` too: Providers' routes serve a row with no source as Providers' own (#884), so every
# writer names where its row came from.
REQUIRED_TEXT = ("id", "kind", "status", "source", "opened_by", "respondent_user_id")
APPEND_ONLY = ("evidence", "responses", "information_requests", "events")


def validate_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Raise ValueError naming the first part of the contract the row breaks; return the row."""
    from core.dispute_cases import KINDS, LINK_TYPES
    if not isinstance(row, dict):
        raise ValueError("a dispute case must be a document")
    for key in REQUIRED_TEXT:
        if not isinstance(row.get(key), str) or not row[key]:
            raise ValueError(f"a dispute case needs {key}")
    if row["kind"] not in KINDS:
        raise ValueError(f"unknown dispute kind {row['kind']!r}")
    if type(row.get("version")) is not int or row["version"] < 1:
        raise ValueError("a dispute case needs an integer version from 1")
    links = row.get("links")
    if not isinstance(links, list):
        raise ValueError("a dispute case needs a links list")
    for link in links:
        if (not isinstance(link, dict) or link.get("type") not in LINK_TYPES or not isinstance(link.get("id"), str)
                or not link["id"] or type(link.get("verified")) is not bool or not isinstance(link.get("asserted_by"), str)):
            raise ValueError(f"a dispute link must be {{type, id, verified, asserted_by}} with a known type: {link!r}")
    for key in APPEND_ONLY:
        if not isinstance(row.get(key), list):
            raise ValueError(f"a dispute case needs an {key} list")
    return row
