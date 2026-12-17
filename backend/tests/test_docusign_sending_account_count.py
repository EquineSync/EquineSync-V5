"""backend/scripts/docusign_sending_account_count.py: the read-only count of unfinished envelopes by sending account.

The lead on #2077 (7792701322): an envelope sent from a former DocuSign account stops getting updates here, so before
the account changes, staff learn how many are unfinished, by status, totals only.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docusign_sending_account_count.py"
sys.path.insert(0, str(SCRIPT.parent))
import docusign_sending_account_count as counter  # noqa: E402

IN_USE = "acct-now-secret"


def request(status, account=IN_USE, *, local=True, sent=True, uncertain=0, **extra):
    row = {"id": "request-secret", "barn_id": "barn-secret", "title": "Boarding agreement secret",
           "provider_envelope_id": "envelope-secret", "signers": [{"name": "Person Secret", "email": "secret@x.invalid"}]}
    if local:
        row["local_status"] = status
    else:
        row["status"] = status
    if sent:
        row["docusign_send"] = {"state": "sent", "sent": {"mode": "sandbox", "text": "ref-secret",
                                                          **({} if account is ... else {"account_id": account})}}
    if uncertain:
        attempts = [{"attempt_id": f"attempt-secret-{n}", "claimed_at": "2026-12-16T09:00:00+00:00",
                     "contents": {"account_id": "acct-attempt-secret", "text": "ref-secret"}} for n in range(uncertain)]
        row.setdefault("docusign_send", {"state": "unresolved"})["uncertain"] = attempts
    return {**row, **extra}


ROWS = [
    # From the account in use: three unfinished, one final.
    request("sent"), request("viewed"), request("provider_attention"), request("completed"),
    request("sent", account=f"  {IN_USE} "),                       # spaces around it: the same account
    # From a former account: two unfinished, four final.
    request("sent", account="acct-before-secret"), request("viewed", account="acct-before-secret"),
    request("voided", account="acct-before-secret"), request("declined", account="acct-before-secret"),
    request("expired", account="acct-before-secret"), request("completed", account="acct-before-secret"),
    request("sent", account=IN_USE.upper()),                       # case differs: another account, as the webhook has it
    # Sent before sends recorded the account.
    request("sent", account=...), request("viewed", account=None), request("draft", account=""),
    request("completed", account=...),
    # An older row with only "status", and one with neither: read as the app reads them.
    request("viewed", account="acct-before-secret", local=False),
    {"docusign_send": {"state": "sent", "sent": {"account_id": "acct-before-secret"}}},
    request("a status nobody knows secret", account="acct-before-secret"),
    # Never sent: not counted.
    request("draft", sent=False), request("sent", sent=False),
    {"docusign_send": {"state": "sending"}, "local_status": "draft"},
    request("draft", sent=False, docusign_send={"state": "failed", "uncertain": []}),   # attempts settled as absent
    # The lead (7793093316): a send that may have reached DocuSign, unconfirmed, with no envelope recorded.
    request("draft", sent=False, uncertain=1), request("draft", sent=False, uncertain=2),
    request("voided", sent=False, uncertain=1),                     # final: not counted
    # An envelope recorded, with an attempt still listed: counted once, by the account it was sent from.
    request("sent", uncertain=1),
]


@pytest.fixture
def db(isolated_app_database):
    isolated_app_database[counter.COLLECTION].insert_many([dict(row) for row in ROWS])
    return isolated_app_database


def test_unfinished_sent_requests_are_counted_by_sending_account_and_status(db):
    result = counter.count(db, IN_USE)
    assert result["this_account"] == {"sent": 3, "viewed": 1, "provider_attention": 1}
    assert result["another_account"] == {"sent": 2, "viewed": 2, "draft": 1, "other": 1}
    assert result["no_account_on_record"] == {"sent": 1, "viewed": 1, "draft": 1}
    assert result["outcome_unknown"] == {"draft": 2}
    assert result["totals"] == {"this_account": 5, "another_account": 6, "no_account_on_record": 3, "outcome_unknown": 2}


def test_a_request_counts_against_the_account_given_not_one_it_was_sent_from(db):
    # Run with the account about to be used: what was sent from the current one shows as another account's.
    result = counter.count(db, "acct-before-secret")
    assert result["this_account"] == {"sent": 1, "viewed": 2, "draft": 1, "other": 1}
    # The five sent from the account in use now, and the upper-case one.
    assert result["totals"]["another_account"] == 5 + 1 and result["outcome_unknown"] == {"draft": 2}


def test_the_output_is_statuses_and_counts_only(db):
    text = json.dumps(counter.count(db, IN_USE)).lower()
    assert "secret" not in text and "acct" not in text and "@" not in text


def test_the_statuses_it_names_are_the_apps_and_final_is_the_webhooks():
    from core.document_workflows import LOCAL_DOCUMENT_REQUEST_STATUSES
    from core.signature_webhook_gate import TERMINAL
    assert counter.FINAL == TERMINAL
    assert set(counter.OPEN) | counter.FINAL == LOCAL_DOCUMENT_REQUEST_STATUSES
    assert not set(counter.OPEN) & counter.FINAL


def test_the_setup_line_beside_the_account_setting_says_to_run_this_first():
    lines = (SCRIPT.parents[1] / ".env.example").read_text(encoding="utf-8").splitlines()
    at = lines.index("DOCUSIGN_ACCOUNT_ID=")
    start = at
    while start and lines[start - 1].startswith("#"):          # the comment block right above the setting
        start -= 1
    note = " ".join(line.lstrip("# ") for line in lines[start:at])
    assert "backend/scripts/docusign_sending_account_count.py" in note and "Before changing the account" in note, note
    assert "this_account" in note and "outcome_unknown" in note, note


def test_the_projection_reads_only_what_is_counted():
    assert set(counter.PROJECTION) == {"_id", "local_status", "status", "docusign_send.sent.account_id",
                                       "docusign_send.uncertain.attempt_id"}


def test_the_script_writes_nothing_and_imports_no_app_code():
    source = SCRIPT.read_text()
    code = source.split('"""', 2)[2]
    assert not re.search(r"\.(insert|update|delete|replace|bulk_write|drop|find_one_and|rename|create_index)", code)
    assert not re.search(r"^\s*(from|import)\s+(core|routes|server|services)\b", code, re.M)
    assert "--apply" not in source


def test_it_runs_isolated_and_refuses_without_its_settings():
    for missing in ("MONGO_URL", "DB_NAME", "DOCUSIGN_ACCOUNT_ID"):
        env = {**{k: v for k, v in os.environ.items() if k != missing}, "MONGO_URL": "mongodb://127.0.0.1:1",
               "DB_NAME": "x", "DOCUSIGN_ACCOUNT_ID": IN_USE}
        env.pop(missing)
        done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 2, missing
        assert "Set MONGO_URL, DB_NAME and DOCUSIGN_ACCOUNT_ID" in done.stderr
        assert "secret" not in done.stderr + done.stdout


@pytest.mark.parametrize("url", ["not a url", "mongodb://secret-user:secret-pass@127.0.0.1:1/?bad=option",
                                 "mongodb://127.0.0.1:1/?readPreference=secret-pref"])  # its warning quotes the value
def test_a_failure_never_echoes_the_connection_string_or_the_account(url):
    env = {**os.environ, "MONGO_URL": url, "DB_NAME": "x", "DOCUSIGN_ACCOUNT_ID": IN_USE}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert "secret" not in done.stderr + done.stdout and "not a url" not in done.stderr + done.stdout
