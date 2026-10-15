"""Template rows are not extracted items; uncertainty and zero facts survive."""
import json

import pytest

from services.ai_draft_extractor import (
    OpenAIDraftExtractor, INVENTORY_CANDIDATE_TEMPLATE,
    INVOICE_CANDIDATE_TEMPLATE, SERVICE_HISTORY_CANDIDATE_TEMPLATE,
    WORK_TICKET_CANDIDATE_TEMPLATE,
)


def parse(payload, source_type="voice_transcript"):
    return OpenAIDraftExtractor(api_key="offline-test-only")._parse_output(
        {"output_text": json.dumps(payload)}, source_type=source_type,
    )


def test_empty_schema_templates_do_not_become_inventory_invoice_or_work_items():
    result = parse({
        "draft_inventory_candidates": [INVENTORY_CANDIDATE_TEMPLATE, {}],
        "draft_invoice_candidates": [INVOICE_CANDIDATE_TEMPLATE],
        "draft_service_history_candidates": [SERVICE_HISTORY_CANDIDATE_TEMPLATE],
        "draft_work_ticket_candidates": [WORK_TICKET_CANDIDATE_TEMPLATE],
        "draft_tasks": [None, "  ", {}, {"review_status": "needs_review"}],
        "draft_records": [{"record_type": "work", "source_confidence": 0.8}],
        "review_questions": ["Which latch needs repair?"],
        "missing_information": ["Horse not identified"],
    })
    for key in ["draft_inventory_candidates", "draft_invoice_candidates", "draft_service_history_candidates",
                "draft_work_ticket_candidates", "draft_tasks", "draft_records"]:
        assert result[key] == []
    assert result["review_questions"] == ["Which latch needs repair?"]
    assert result["missing_information"] == ["Horse not identified"]
    assert result["draft_only"] is True
    assert result["review_required"] is True
    assert "ai_autonomous_mutation" in result["blocked_actions"]


@pytest.mark.parametrize("source_type", ["voice_transcript", "photo_inventory", "invoice", "service_invoice"])
def test_zero_false_and_genuine_incomplete_inventory_rows_survive(source_type):
    result = parse({
        "draft_inventory_candidates": [
            {"item_name": "Feed", "quantity": 0, "source_confidence": 0, "reorder_candidate": False},
            {"notes": ["Label is unreadable; confirm contents before adding this bag."]},
            {"quantity": 0},
            {"reorder_candidate": False},
            {"source_confidence": 0, "review_status": "needs_review", "notes": ["  "]},
        ],
    }, source_type)
    rows = result["draft_inventory_candidates"]
    assert len(rows) == 4
    assert rows[0]["quantity"] == 0
    assert rows[0]["source_confidence"] == 0
    assert rows[0]["reorder_candidate"] is False
    assert rows[1]["item_name"] is None
    assert "Label is unreadable" in rows[1]["notes"][0]
    assert rows[2]["quantity"] == 0
    assert rows[3]["reorder_candidate"] is False
    assert all(row["review_status"] == "needs_review" for row in rows)


def test_real_invoice_zero_and_uncertain_work_details_are_not_discarded():
    result = parse({
        "draft_invoice_candidates": [INVOICE_CANDIDATE_TEMPLATE, {"total": 0, "notes": ["No charge shown"]}],
        "draft_work_ticket_candidates": [WORK_TICKET_CANDIDATE_TEMPLATE, {"details": "Latch loose; stall number unclear", "source_confidence": 0.2}],
        "draft_tasks": ["Ask manager which gate", "  "],
    })
    assert result["draft_invoice_candidates"] == [{"total": 0, "notes": ["No charge shown"]}]
    assert result["draft_work_ticket_candidates"] == [{"details": "Latch loose; stall number unclear", "source_confidence": 0.2}]
    assert result["draft_tasks"] == ["Ask manager which gate"]
