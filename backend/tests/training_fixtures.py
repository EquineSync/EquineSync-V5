"""Rows for tests that insert training programs or enrollments directly (lead, 2 Nov 2026).

training_programs and training_enrollments each carry a unique, non-partial index on
(barn_id, create_request_id), created by the app (core/training_programs.py). Every row the app
writes has a create_request_id; a raw test row without one collides with any other raw row of the
same barn once the index exists on the shared test database. Insert through these helpers, or set
create_request_id yourself. The production index is left as it is (no migration).
"""
from __future__ import annotations

import uuid
from typing import Any, Dict


def with_request_id(row: Dict[str, Any], prefix: str = "fixture") -> Dict[str, Any]:
    """The row with a unique create_request_id unless it already has one."""
    if row.get("create_request_id"):
        return row
    return {**row, "create_request_id": f"{prefix}-{row.get('id') or uuid.uuid4().hex}"}


def insert_enrollment(db, row: Dict[str, Any]) -> Dict[str, Any]:
    stored = with_request_id(row, "enrollment")
    db.training_enrollments.insert_one(dict(stored))
    return stored


def insert_program(db, row: Dict[str, Any]) -> Dict[str, Any]:
    stored = with_request_id(row, "program")
    db.training_programs.insert_one(dict(stored))
    return stored
