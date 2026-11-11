"""Provenance on the manual accounting CSV export (FF-36-R004, slice A).

Behind ``FINANCE_FEATURES=export_provenance``. Off, the export is unchanged.

On, every exported row also names:

* the legal entity it belongs to (the barn's id and name),
* when the source record was created (``source_created_at``), separate from
  its transaction date,
* the version of the category-to-account rule that produced its account
  (``mapping_version``), and
* whether that rule had something to map (``account_mapping``).

An expense with no category is not guessed into "uncategorized": its account
is left blank, it is marked ``unmapped`` and it is listed in
``unmapped_items`` so the reviewer sees it before importing. The manifest
also previews every mapping it used.

This is still a manual review export. Nothing here posts to QuickBooks or any
other ledger; a direct connector stays deferred.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

MAPPING_VERSION = "manual-csv-v1"
COLUMNS = ("legal_entity_id", "legal_entity_name", "source_created_at", "mapping_version", "account_mapping")
UNMAPPED_REASON = "No category is recorded, so no account was chosen. Add a category or map it by hand before importing."
MESSAGE = ("Each row names its barn, when its record was created and the mapping version. "
           "Rows marked unmapped have no account: review them before importing.")


def _iso(value: Any) -> str:
    """A created time as text: a string exactly as recorded, a datetime in ISO form, anything else blank."""
    if isinstance(value, str):
        return value
    return value.isoformat() if isinstance(value, datetime) else ""


def _blank(value: Any) -> bool:
    """No category the account rule can use. Mirrors ``_accounting_label`` in routes/backlog.py, which turns
    underscores into spaces, so "_" is as blank as "" and never becomes a guessed "uncategorized" account."""
    return not str(value or "").replace("_", " ").strip()


def stamp(rows: List[Dict[str, Any]], *, barn_id: str, barn_name: Optional[str],
          created_at: Mapping[Tuple[str, str], Any], categories: Mapping[str, Any]) -> Dict[str, Any]:
    """Add provenance to the export rows in place; return the manifest additions.

    ``created_at`` maps (source, record id) to the record's created time.
    ``categories`` maps an expense id to the category recorded on it.
    """
    unmapped: List[Dict[str, str]] = []
    preview: Dict[Tuple[str, str], Dict[str, str]] = {}
    for row in rows:
        source, record_id = row["source"], row["transaction_id"]
        record_id = record_id if isinstance(record_id, str) else None  # an unusable id has no provenance to look up
        mapped = not (source == "expense" and _blank(categories.get(record_id)))
        if not mapped:
            row["account"] = ""
            unmapped.append({"source": source, "transaction_id": record_id, "reason": UNMAPPED_REASON})
        else:
            label = str(categories.get(record_id) or "") if source == "expense" else "invoice"
            preview.setdefault((source, label), {"source": source, "from": label, "account": row["account"]})
        created = created_at.get((source, record_id))
        row.update({"legal_entity_id": barn_id, "legal_entity_name": barn_name or "",
                    "source_created_at": _iso(created),
                    "mapping_version": MAPPING_VERSION, "account_mapping": "mapped" if mapped else "unmapped"})
    return {"mapping_version": MAPPING_VERSION, "unmapped_items": unmapped,
            "mapping_preview": [preview[key] for key in sorted(preview)], "provenance_message": MESSAGE}


def columns(existing: Iterable[str]) -> List[str]:
    """The export's columns with the provenance columns after the identity ones."""
    out = list(existing)
    at = out.index("transaction_date") + 1 if "transaction_date" in out else len(out)
    return out[:at] + list(COLUMNS) + out[at:]
