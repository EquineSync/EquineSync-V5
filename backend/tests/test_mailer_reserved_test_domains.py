"""Mail for a reserved test domain (RFC 2606: example.com/.net/.org, and the example, test, invalid and localhost
top-level names) is never handed to the provider outside the test suite. It is answered as an environment without a
mail service answers, so every caller handles it as it already does. Inside the suite (APP_ENV=test) the provider is
stubbed and reserved addresses still take the real path, which is what the rest of the suite relies on.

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
])
def test_reserved_test_domain_reads_only_the_domain(address, expected):
    assert mailer.reserved_test_domain(address) == expected
