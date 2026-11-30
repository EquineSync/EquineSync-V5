"""A strict JSON Schema derived from the example object the extractor already sends.

The extractor asks for JSON by showing an example object (``output_schema_hint``) rather
than a formal schema. A model with ``strict_schema`` (services/ai_model_shapes), and the eval's
structured arms, need a schema, so this builds one from that same example, with the fields it
shows and ``review_questions`` at the root, which every draft may need:

- every object lists all its keys as required, with ``additionalProperties: false``
  (both providers' strict modes require this);
- an example ``None`` may be a string, a number or null; an example number may be a number or
  null; an example string may be a string or null; booleans stay booleans;
- a non-empty example list takes its first element's shape;
- an empty example list has no shape to copy, so the few whose items are records get one
  below (line items, count estimates, expense, task and schedule candidates); the rest are
  lists of strings.

Unions use ``anyOf``, which OpenAI strict mode accepts. Claude structured outputs allow at most
16 union-typed fields per schema (the app's shapes have 7 to 48), so ``flat=True`` gives Claude a
schema with no unions: every scalar is a string (an empty string is a blank, a number is written
as text) and booleans stay booleans.
"""
from __future__ import annotations

import json
from typing import Any, Dict

NULLABLE_SCALAR = {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "null"}]}
NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}]}
NULLABLE_NUMBER = {"anyOf": [{"type": "number"}, {"type": "null"}]}


def _record(**fields: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


EMPTY_LIST_ITEMS = {
    "line_items": _record(description=NULLABLE_STRING, quantity=NULLABLE_NUMBER, unit=NULLABLE_STRING,
                          unit_price=NULLABLE_NUMBER, amount=NULLABLE_NUMBER),
    "visible_count_estimates": _record(item=NULLABLE_STRING, count=NULLABLE_NUMBER, note=NULLABLE_STRING),
    "draft_expense_candidates": _record(description=NULLABLE_STRING, amount=NULLABLE_NUMBER, category=NULLABLE_STRING,
                                        notes=NULLABLE_STRING),
    "draft_tasks": _record(title=NULLABLE_STRING, details=NULLABLE_STRING, due_date=NULLABLE_STRING),
    "draft_schedule_candidates": _record(title=NULLABLE_STRING, date=NULLABLE_STRING, time=NULLABLE_STRING,
                                         details=NULLABLE_STRING),
}


# Where an example can't show the real shape: strict mode refuses anything but what the schema allows, so a wrong guess
# here doesn't fail, it silently takes the field away.
KEY_SHAPES = {
    "region_xywh": {"anyOf": [{"type": "array", "items": {"type": "number"}}, {"type": "null"}]},
    "reorder_candidate": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
    "certificate": _record(type={"anyOf": [{"type": "string", "enum": ["coggins", "health_certificate"]}, {"type": "null"}]},
                           veterinarian_name=NULLABLE_STRING, veterinarian_name_clear={"type": "boolean"}),
    # FF-08-R007 (c), the Care checklist's findings: a kind from a fixed list, ids, whole-number offsets or no span.
    "findings": {"type": "array", "items": _record(
        kind={"type": "string", "enum": ["conflict", "unclear", "missing_detail"]},
        source_ids={"type": "array", "items": {"type": "string"}},
        span={"anyOf": [_record(source_id={"type": "string"}, field={"type": "string"}, start={"type": "integer"},
                                end={"type": "integer"}), {"type": "null"}]})},
}


def flatten(schema: Any) -> Any:
    """The same schema with every union replaced by a plain string."""
    if isinstance(schema, dict):
        if "anyOf" in schema:
            return {"type": "string"}
        return {k: flatten(v) for k, v in schema.items()}
    if isinstance(schema, list):
        return [flatten(v) for v in schema]
    return schema


def derive(value: Any, key: str | None = None) -> Dict[str, Any]:
    if key in KEY_SHAPES:
        return KEY_SHAPES[key]
    if isinstance(value, dict):
        return {"type": "object", "properties": {k: derive(v, k) for k, v in value.items()},
                "required": list(value), "additionalProperties": False}
    if isinstance(value, list):
        if value:
            return {"type": "array", "items": derive(value[0], key)}
        return {"type": "array", "items": EMPTY_LIST_ITEMS.get(key or "", {"type": "string"})}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, (int, float)):
        return NULLABLE_NUMBER
    if isinstance(value, str):
        return NULLABLE_STRING
    return NULLABLE_SCALAR


def schema_for(hint_json: str, flat: bool = False) -> Dict[str, Any]:
    """The schema for one source type, from ``output_schema_hint(source_type)``."""
    schema = derive(json.loads(hint_json))
    # The instruction tells every draft to add a review_questions entry when unsure; a closed schema must leave room.
    schema["properties"].setdefault("review_questions", {"type": "array", "items": {"type": "string"}})
    schema["required"] = list(schema["properties"])
    return flatten(schema) if flat else schema
