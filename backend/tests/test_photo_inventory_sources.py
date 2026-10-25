"""FF-05-R006: one room photo yields one candidate per visible object, each
with where it was seen. A malformed reference is dropped, never repaired;
unknown counts and closed containers stay unknown; a category is not a
safety statement."""
import json

from services import ai_draft_extractor as x


def _normalized(candidates):
    parsed = {"draft_inventory_candidates": candidates}
    x._normalize_inventory_candidates(parsed)
    return parsed["draft_inventory_candidates"]


def test_photo_prompt_asks_for_one_candidate_per_object_with_a_reference():
    text = x.image_request_text("photo_inventory", "Count visible inventory.")
    assert "each distinct visible object" in text and "quantity to null" in text
    assert "up to 12 candidates" in text  # keeps a cluttered room inside the output budget
    assert "closed or opaque containers" in text and "never says an item is safe" in text
    schema = json.loads(x.output_schema_hint("photo_inventory"))
    assert schema["draft_inventory_candidates"][0]["source_reference"] == {"region_xywh": None, "description": None}
    # Other sources are unchanged.
    assert "Photo rules" not in x.image_request_text("invoice", "Read the invoice.")
    assert "source_reference" not in json.loads(x.output_schema_hint("invoice"))["draft_inventory_candidates"][0]


def test_references_are_kept_only_when_well_formed():
    good, outside, flipped, words_only, junk = _normalized([
        {"item_name": "Saddle", "source_reference": {"region_xywh": [0.1, 0.2, 0.3, 0.25], "description": " left rack "}},
        {"item_name": "Bucket", "source_reference": {"region_xywh": [0.8, 0.1, 0.5, 0.2], "description": None}},
        {"item_name": "Bridle", "source_reference": {"region_xywh": [0.1, 0.1, 0, 0.2]}},
        {"item_name": "Feed bin", "source_reference": {"region_xywh": "top", "description": "closed bin, contents unknown"}},
        {"item_name": "Rope", "source_reference": "somewhere"},
    ])
    assert good["source_reference"] == {"region_xywh": [0.1, 0.2, 0.3, 0.25], "description": "left rack"}
    assert outside["source_reference"] is None and flipped["source_reference"] is None
    assert words_only["source_reference"] == {"region_xywh": None, "description": "closed bin, contents unknown"}
    assert junk["source_reference"] is None


def test_a_reference_alone_is_not_a_candidate():
    assert _normalized([{"source_reference": {"region_xywh": [0, 0, 1, 1], "description": "whole photo"}}]) == []
