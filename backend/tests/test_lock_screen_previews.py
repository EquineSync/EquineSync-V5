"""FF-48-R003: a push is drawn on the lock screen, so it carries only a generic preview (core/lock_screen), and a
caller that tries to send record content is refused before anything reaches Google."""
import httpx
import pytest

from core import fcm_push, lock_screen
from notifications import PUSH_PROOF_BODY, PUSH_PROOF_DATA, PUSH_PROOF_TITLE

TOKEN = "fcm-token-" + "x" * 140


def never_called(request):  # the refusal comes first: no request is made
    raise AssertionError("a non-generic notification reached the transport")


def test_the_founders_push_proof_is_one_of_the_generic_previews():
    lock_screen.require_generic(PUSH_PROOF_TITLE, PUSH_PROOF_BODY, PUSH_PROOF_DATA)
    assert PUSH_PROOF_TITLE == lock_screen.TITLE and PUSH_PROOF_BODY in lock_screen.PREVIEWS


@pytest.mark.parametrize("title, body, data, field", [
    ("Mia Lowe", PUSH_PROOF_BODY, None, "title"),
    ("EquineSync", "Biscuit's colic check is overdue", None, "body"),
    ("EquineSync", "Invoice INV-104 for $420.00 is due", None, "body"),
    ("EquineSync", "Your assistant drafted: the rider left the gate open", None, "body"),
    ("EquineSync", PUSH_PROOF_BODY, {"type": "update", "horse_id": "h-1"}, "data"),
    ("EquineSync", PUSH_PROOF_BODY, {"type": "lesson_moved"}, "data"),
    ("EquineSync", PUSH_PROOF_BODY, {"privacy": "full"}, "data"),
])
def test_record_content_is_refused_and_the_refusal_names_the_field_only(title, body, data, field):
    with pytest.raises(lock_screen.NotGeneric) as refused:
        lock_screen.require_generic(title, body, data)
    assert str(refused.value) == field


@pytest.mark.anyio
async def test_fcm_refuses_a_non_generic_push_before_any_request(monkeypatch):
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    with pytest.raises(lock_screen.NotGeneric):
        await fcm_push.send_message(TOKEN, title="EquineSync", body="Biscuit's colic check is overdue",
                                    transport=httpx.MockTransport(never_called), bearer="test-bearer")
    with pytest.raises(lock_screen.NotGeneric):
        await fcm_push.send_message(TOKEN, title="EquineSync", body=PUSH_PROOF_BODY, data={"rider": "Mia Lowe"},
                                    transport=httpx.MockTransport(never_called), bearer="test-bearer")


@pytest.mark.anyio
async def test_a_generic_update_is_sent_as_written(monkeypatch):
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    seen = {}

    def handler(request):
        import json
        seen["message"] = json.loads(request.content)["message"]
        return httpx.Response(200, json={"name": "projects/equinesync-pilot/messages/0:1"})

    body = "You have a new update. Open EquineSync to see it."
    result = await fcm_push.send_message(TOKEN, title="EquineSync", body=body, data={"type": "update", "privacy": "generic"},
                                         transport=httpx.MockTransport(handler), bearer="test-bearer")
    assert result["provider_ok"] is True
    assert seen["message"]["notification"] == {"title": "EquineSync", "body": body}
