"""Execute the existing pure presence/card functions without app or DB imports.

Mounted API/normal UI evidence is separate; these cases verify only that the
actual card projection describes recorded presence, not freshness/completion.
"""
import ast
from pathlib import Path

import pytest


def actual_card_function():
    path = Path(__file__).parents[1] / "routes" / "horse_ledger.py"
    source = ast.parse(path.read_text())
    presence = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_has_recorded_summary_value")
    card = next(node for node in ast.walk(source) if isinstance(node, ast.FunctionDef)
                and node.name == "_card")
    namespace = {"Any": object}
    exec(compile(ast.Module(body=[presence, card], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["_card"]


@pytest.mark.parametrize("value", [0, False, {"amount": 0}, {"required": False},
                                   [{"amount": 0, "required": False}], {"instructions": "Recorded instruction"}])
def test_record_presence_does_not_assert_freshness_or_completed_care(value):
    card = actual_card_function()("feeding", "Feeding", value)
    assert card == {"key": "feeding", "label": "Feeding", "status": "up_to_date",
                    "message": "Details recorded."}


@pytest.mark.parametrize("value", [None, "", "   ", [], {},
                                   {"schedule": [{"instructions": {"steps": [None, {}, []]}}]}])
def test_empty_sections_remain_truthfully_not_recorded(value):
    card = actual_card_function()("feeding", "Feeding", value)
    assert card == {"key": "feeding", "label": "Feeding", "status": "not_recorded",
                    "message": "Nothing recorded yet."}
