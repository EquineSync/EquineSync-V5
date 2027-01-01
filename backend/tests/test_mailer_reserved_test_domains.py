"""Mail for a reserved test domain (RFC 2606: example.com/.net/.org, and the example, test, invalid and localhost
top-level names) is never handed to the provider outside the test suite. It is answered as an environment without a
mail service answers, so every caller handles it as it already does. Inside the suite (APP_ENV=test) reserved
addresses still take the real path, which is what the rest of the suite relies on; tests that send stub the provider
themselves.

No app, no database and no network: the provider module is replaced by a recorder for each test.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import types

import pytest

import mailer

NOT_CONFIGURED = {"status": "dev_logged", "dev": True}


@pytest.fixture
def provider(monkeypatch):
    """A stand-in for the provider's module: records each send and answers as the provider does on success."""
    calls = []

    def send(params):
        calls.append(params)
        return {"id": "msg_recorded"}

    fake = types.ModuleType("resend")
    fake.api_key = None
    fake.Emails = types.SimpleNamespace(send=send)
    monkeypatch.setitem(sys.modules, "resend", fake)
    monkeypatch.setenv("RESEND_API_KEY", "re_placeholder_for_this_test")
    return calls


def _send(to, **kwargs):
    return asyncio.run(mailer.send(to, "Subject line", html="<p>Hello</p>", **kwargs))


@pytest.mark.parametrize("env", ["production", "staging", "development", ""])
@pytest.mark.parametrize("to", [
    "owner@example.com", "Owner@Example.COM", "a.person@mail.example.org", "someone@example.net.",
    "Sample Person <rider@example.com>", "kid@barn.test", "x@host.invalid", "y@box.localhost", "z@site.example",
])
def test_a_reserved_address_is_never_handed_to_the_provider_outside_the_suite(provider, monkeypatch, env, to):
    monkeypatch.setenv("APP_ENV", env)
    assert _send(to) == NOT_CONFIGURED
    assert provider == []


@pytest.mark.parametrize("to", [
    "owner@equine-sync.com", "person@example.co", "person@notexample.com", "person@example.com.au",
    "person@testing.org", "person@test.example-barn.com", "person@invalidation.net",
])
def test_an_ordinary_address_still_reaches_the_provider(provider, monkeypatch, to):
    monkeypatch.setenv("APP_ENV", "production")
    assert _send(to) == {"status": "sent", "id": "msg_recorded", "dev": False}
    assert [call["to"] for call in provider] == [[to]]


def test_inside_the_suite_a_reserved_address_takes_the_real_path(provider, monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    assert _send("owner@example.com")["status"] == "sent"
    assert [call["to"] for call in provider] == [["owner@example.com"]]


def test_a_recovery_message_to_a_reserved_address_is_held_too(provider, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    result = asyncio.run(mailer.send("owner@example.com", "Reset", template="password_reset",
                                     variables={"reset_url": "https://app.invalid/reset"}))
    assert result == NOT_CONFIGURED
    assert provider == []


def test_without_a_mail_key_nothing_changes(monkeypatch, caplog):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("RESEND_API_KEY", "")
    with caplog.at_level(logging.INFO, logger="equinesync.mailer"):
        assert _send("owner@example.com") == NOT_CONFIGURED
    assert "reserved test domain" not in caplog.text       # the unconfigured branch answered, as before


def test_the_log_names_the_reserved_name_never_the_address(provider, monkeypatch, caplog):
    monkeypatch.setenv("APP_ENV", "production")
    with caplog.at_level(logging.INFO, logger="equinesync.mailer"):
        _send("Pat.Private-Person@stable.example.com")
    assert "reserved test domain example.com" in caplog.text
    assert "pat" not in caplog.text.lower() and "stable" not in caplog.text


@pytest.mark.parametrize("address,expected", [
    ("a@example.com", "example.com"), ("a@deep.sub.example.org", "example.org"), ("a@x.test", "test"),
    ("a@example", "example"), ("a@EXAMPLE.NET.", "example.net"),
    ("a@example.com.evil.io", None), ("example.com", None), ("", None), (None, None), ("a@", None),
    (["a@example.com"], None), (42, None),
])
def test_reserved_test_domain_reads_only_the_domain(address, expected):
    assert mailer.reserved_test_domain(address) == expected


# C47 (core/invite_holds.py): while the minor sender policy is on, what a sender reads of a send must not tell a held
# minor's invitation from an adult's. A held one reads "saved". Under APP_ENV=production (staging runs it too) a
# reserved address's send now answers dev_logged, so there it must read "saved" too; elsewhere the "not sent" word
# stays for whoever is testing. A send the provider refused ("sandbox") really happened, so its word stays everywhere.
from core import invite_holds  # noqa: E402

SENDS = [{"status": "dev_logged"}, {"status": "sandbox", "resend": True}, {"status": "error"},
         {"status": "held_for_guardian"}, {"status": "sent"}]


def _invite():
    return {"id": "inv_1", "email": "rider@example.com", "held_for_guardian": True, "sends": [dict(s) for s in SENDS]}


@pytest.mark.parametrize("env", ["production", "prod", "Production"])
def test_in_production_a_send_never_handed_to_the_provider_reads_saved_like_a_held_one(monkeypatch, env):
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setattr(invite_holds, "in_effect", lambda: True)
    out = invite_holds.public_invite(_invite())
    assert out["sends"] == [{"status": "saved"}, {"status": "sandbox", "resend": True}, {"status": "error"},
                            {"status": "saved"}, {"status": "saved"}]
    assert "held_for_guardian" not in out


@pytest.mark.parametrize("env", ["test", "development", "local", ""])
def test_outside_production_the_not_sent_words_stay(monkeypatch, env):
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setattr(invite_holds, "in_effect", lambda: True)
    out = invite_holds.public_invite(_invite())
    assert [s["status"] for s in out["sends"]] == ["dev_logged", "sandbox", "error", "saved", "saved"]


@pytest.mark.parametrize("env", ["production", "development"])
def test_with_the_policy_off_a_send_written_under_it_still_reads_saved(monkeypatch, env):
    # Turning the policy off must not reveal which sends it held: those written under it keep their one word, and a
    # failure still reads as failed.
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setattr(invite_holds, "in_effect", lambda: False)
    row = {"id": "inv_1", "email": "rider@example.com",
           "sends": [{**s, invite_holds.MARKER: True} for s in SENDS]}
    out = invite_holds.public_invite(row)
    assert [s["status"] for s in out["sends"]] == ["saved", "saved", "error", "saved", "saved"]


# FF-29-R007 PR 1: mailer.send renders its template inside a try. A template that fails to render is answered as a
# definite failure, "error" with reason "render_failed", and nothing is handed to the provider. On main it raised before
# the send's own try: the invoice notice then read an unknown outcome, and the invite routes answered 500.
RENDER_FAILED = {"status": "error", "reason": "render_failed", "error": "template render failed", "dev": False}


def _break_template(monkeypatch, name):
    """``name`` fails to render as a stray brace in its markup would (str.format_map raises ValueError). Every other
    template, the layouts included, is read as stored."""
    real = mailer._load_template
    monkeypatch.setattr(mailer, "_load_template", lambda n: "<style>p { color: red }</style>" if n == name else real(n))


def _answered(**kwargs):
    """mailer.send's answer, or the name of what it raised instead, so that a raise fails the assertion, not the call."""
    try:
        return asyncio.run(mailer.send("Pat.Private@stable.example.org", "Subject line", **kwargs))
    except Exception as raised:  # noqa: BLE001 - reported by the assertion that reads it
        return {"raised": type(raised).__name__}


@pytest.mark.parametrize("template,kwargs", [
    ("barn_invoice_notice", {"preserve_ambiguity": True}),   # the invoice notice
    ("onboarding_invite", {"preserve_ambiguity": True}),     # invitations, reminders and guardian invitations
    ("provider_invoice_notice", {}),                         # a caller that keeps today's answers
    ("password_reset", {"base": "_base_auth"}),              # a link mail
])
def test_a_template_that_fails_to_render_is_answered_render_failed_and_reaches_no_provider(provider, monkeypatch,
                                                                                         template, kwargs):
    _break_template(monkeypatch, template)
    assert _answered(template=template, variables={"full_name": "Pat Private"}, **kwargs) == RENDER_FAILED
    assert provider == []


def test_a_broken_layout_is_a_render_failure_too(provider, monkeypatch):
    _break_template(monkeypatch, "_base")
    assert _answered(template="onboarding_invite", variables={}, preserve_ambiguity=True) == RENDER_FAILED
    assert provider == []


def test_without_a_mail_key_a_template_that_fails_to_render_still_reads_render_failed(monkeypatch):
    # The message could not be built, so it reads as a failure, not as "not configured" (dev_logged).
    monkeypatch.setenv("RESEND_API_KEY", "")
    _break_template(monkeypatch, "onboarding_invite")
    assert _answered(template="onboarding_invite", variables={}, preserve_ambiguity=True) == RENDER_FAILED


def test_the_render_failure_log_names_the_template_and_error_type_never_the_address_or_a_value(provider, monkeypatch,
                                                                                               caplog):
    # Broken so that the error's own text carries a value: a value used as a format spec ("Invalid format specifier
    # 'Pat Private' ..."). A line that copied the error text would name the person; the line is compared whole.
    real = mailer._load_template
    monkeypatch.setattr(mailer, "_load_template",
                        lambda n: "<p>{title:{owner_name}}</p>" if n == "barn_invoice_notice" else real(n))
    with caplog.at_level(logging.INFO, logger="equinesync.mailer"):
        assert _answered(template="barn_invoice_notice", variables={"title": "Invoice", "owner_name": "Pat Private"},
                         preserve_ambiguity=True) == RENDER_FAILED
    assert [r.getMessage() for r in caplog.records if r.name == "equinesync.mailer"] == [
        "[mailer] not handed to the provider: template render failed template=barn_invoice_notice error_type=ValueError"]
    assert "pat" not in caplog.text.lower() and "stable" not in caplog.text and "Subject line" not in caplog.text
