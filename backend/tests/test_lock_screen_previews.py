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


@pytest.mark.parametrize("value", [["update"], {"type": "update"}, 7])
def test_a_data_value_that_is_not_text_is_refused_not_crashed_on(value):
    with pytest.raises(lock_screen.NotGeneric):
        lock_screen.require_generic("EquineSync", PUSH_PROOF_BODY, {"type": value})


@pytest.mark.parametrize("provider", ["fcm", "expo"])
def test_both_proof_paths_refuse_the_same_way_before_sending_or_recording(monkeypatch, tmp_path, provider):
    """Were the proof text ever changed to record content, both paths answer 500 push_not_generic, send nothing
    and record no send."""
    import notifications
    from test_fcm_push_notifications import EXPO_TOKEN, FCM_TOKEN, MANAGER, _DB, _client
    key = tmp_path / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FCM_PROJECT_ID", "equinesync-pilot")
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_FILE", str(key))
    sent = []

    async def fake_send(*args, **kwargs):
        sent.append(kwargs)
        return {"provider": "fcm", "provider_ok": True}

    class NoPost(httpx.AsyncClient):
        async def post(self, *args, **kwargs):
            sent.append(kwargs)
            raise AssertionError("the Expo proof reached the network")

    monkeypatch.setattr(fcm_push, "send_message", fake_send)
    monkeypatch.setattr(notifications.httpx, "AsyncClient", NoPost)
    db = _DB()
    client = _client(db, MANAGER)
    token = {"provider": "fcm", "push_token": FCM_TOKEN} if provider == "fcm" else {"expo_push_token": EXPO_TOKEN}
    assert client.post("/api/notifications/push-token", json={**token, "platform": "ios"}).status_code == 200
    monkeypatch.setattr(notifications, "PUSH_PROOF_BODY", "Biscuit's colic check is overdue")
    r = client.post("/api/notifications/push-proof/send-me")
    assert r.status_code == 500 and r.json()["detail"] == "push_not_generic" and "Biscuit" not in r.text
    assert sent == [] and db[notifications.PUSH_SEND_COLLECTION].rows == []
