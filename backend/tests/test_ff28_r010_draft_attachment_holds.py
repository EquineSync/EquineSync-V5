"""FF-28-R010 PR 1 (`draft_attachment_holds`, live): the staff composer's private draft keeps the ids of the files its
author chose (`draft_attachment_ids`), so a file that later goes missing can hold Send instead of vanishing.

The field is registered and validated like the participant reply's `attachment_ids`: a list of at most 20 distinct
ids, each 1-256 characters. It lives only in the private draft; it is never part of POST /messages.
"""
import pytest
from fastapi import HTTPException

from core import input_recovery


def composer(**form):
    return {"form": {"subject": "Farrier Friday", "body": "Bring Comet in", "visibility": "staff_only", **form}}


def refused(payload):
    with pytest.raises(HTTPException) as caught:
        input_recovery.validate_payload("message_composer", payload)
    assert caught.value.status_code == 422
    assert caught.value.detail["code"] == "recovery_schema_invalid"


def test_a_draft_may_keep_the_files_it_chose():
    input_recovery.validate_payload("message_composer", composer(draft_attachment_ids=["f1", "f2"]))
    input_recovery.validate_payload("message_composer", composer(draft_attachment_ids=[]))
    input_recovery.validate_payload("message_composer", composer(draft_attachment_ids=[f"f{i}" for i in range(20)]))
    input_recovery.validate_payload("message_composer", composer(draft_attachment_ids=["x" * 256]))


def test_a_draft_saved_before_this_change_still_validates():
    input_recovery.validate_payload("message_composer", composer())


@pytest.mark.parametrize("ids", [
    "f1",                                  # not a list
    {"f1": True},                          # not a list
    [f"f{i}" for i in range(21)],          # more than 20
    ["f1", "f1"],                          # repeated
    [""],                                  # empty id
    ["x" * 257],                           # too long
    [1],                                   # not a string
    [{"attachment_id": "f1"}],             # not a string
    [None],
], ids=["string", "dict", "21", "repeated", "empty", "too_long", "number", "object", "none"])
def test_anything_else_is_refused(ids):
    refused(composer(draft_attachment_ids=ids))


def test_the_composer_still_refuses_fields_it_does_not_register():
    refused(composer(attachment_ids=["f1"]))
