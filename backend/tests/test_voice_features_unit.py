"""Siri voice actions: pieces that need no database (always runs)."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

from core import voice_features as vf


def test_switch_and_origin_parsing():
    assert vf.enabled(env={"VOICE_FEATURES": "x, Siri "}) is True
    assert vf.enabled(env={}) is False
    assert vf.origin_of({"x-client-origin": " SIRI "}) == "siri"
    assert vf.origin_of({"x-client-origin": "app"}) is None and vf.origin_of(None) is None


def _call(headers):
    sent, called = [], []

    async def app(scope, receive, send):
        called.append(True)

    async def send(message):
        sent.append(message)
    asyncio.run(vf.VoiceOriginGate(app)({"type": "http", "headers": headers}, None, send))
    return sent, called


def test_gate_refuses_siri_origin_while_off_and_reads_the_first_header():
    with patch.dict("os.environ", {"VOICE_FEATURES": ""}):
        sent, called = _call([(b"x-client-origin", b"siri"), (b"x-client-origin", b"app")])
        assert not called and sent[0]["status"] == 403
        assert json.loads(sent[1]["body"])["detail"]["code"] == "voice_actions_unavailable"
        sent, called = _call([(b"x-client-origin", b"app"), (b"x-client-origin", b"siri")])
        assert called and not sent  # first header is "app", as Starlette reads it
        sent, called = _call([(b"user-agent", b"x")])
        assert called and not sent
    with patch.dict("os.environ", {"VOICE_FEATURES": "siri"}):
        sent, called = _call([(b"x-client-origin", b"siri")])
        assert called and not sent
    called = []

    async def app(scope, receive, send):
        called.append(scope["type"])
    asyncio.run(vf.VoiceOriginGate(app)({"type": "lifespan"}, None, None))
    assert called == ["lifespan"]


def test_audit_rows_record_the_voice_origin_only_when_present():
    from core.audit import build_entry
    siri = SimpleNamespace(headers={"x-client-origin": "siri", "user-agent": "x"}, client=None)
    app = SimpleNamespace(headers={"user-agent": "x"}, client=None)
    assert build_entry(action="a", request=siri, metadata={"k": 1})["metadata"] == {"k": 1, "client_origin": "siri"}
    assert build_entry(action="a", request=app, metadata={"k": 1})["metadata"] == {"k": 1}
    assert build_entry(action="a", request=None, metadata=None)["metadata"] == {}


def test_audit_origin_rule_matches_the_voice_module():
    # build_entry repeats origin_of's rule inline (it imports no application
    # module, which the dunning and care harnesses pin); keep the two in step.
    from core.audit import build_entry
    for value in ("siri", " SIRI ", "Siri", "app", "siri-shortcut", "", None):
        headers = {} if value is None else {"x-client-origin": value}
        row = build_entry(action="a", request=SimpleNamespace(headers=headers, client=None))
        assert ("client_origin" in row["metadata"]) == (vf.origin_of(headers) == "siri"), value


def test_binding_changes_with_the_feed_plan():
    task = {"id": "t", "updated_at": "1", "template_id": "x", "linked_horse_ids": ["h"], "payload": {"a": 1}}
    plans = [{"horse_id": "h", "feed": {"meals": [{"id": "m", "on": True}]}}]
    changed = [{"horse_id": "h", "feed": {"meals": [{"id": "m", "on": False}]}}]
    assert vf.instruction_binding(task, plans) != vf.instruction_binding(task, changed)
    assert vf.instruction_binding(task, plans) == vf.instruction_binding(dict(task), [dict(plans[0])])
