from datetime import date, timedelta

import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_billing_authority import terms
from .test_trainer_proposal_withdrawal import PAYER, ROOT, TRAINER, propose, respond, workspace


@pytest.fixture
def agreement(client, db):
    start = date.today()
    following = start + timedelta(days=30)
    first = propose(client, "payer-read-first", price_cents=12000, allowance_count=4,
                    effective_from=start.isoformat(), effective_through=(following - timedelta(days=1)).isoformat())
    row, = workspace(client, PAYER)
    ok(respond(client, row, 1))
    return first, following


def amend(client, agreement, **changes):
    first, following = agreement
    return propose(client, "payer-read-amendment", program_id=first["program_id"], agreement_id=first["agreement_id"],
                   effective_from=following.isoformat(), effective_through=(following + timedelta(days=29)).isoformat(),
                   **changes)


@pytest.mark.parametrize("price,count", [(16000, 6), (12000, 4)], ids=["changed", "unchanged-renewal"])
def test_exact_payer_reads_reviewed_versions_and_recorded_prices(client, db, agreement, monkeypatch, price, count):
    amend(client, agreement, price_cents=price, allowance_count=count)
    key = {"id": agreement[0]["agreement_id"]}
    stored = db[tba.AGREEMENTS].find_one(key)
    off, = workspace(client, PAYER)
    assert "amendment_comparison" not in off
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes")
    shown, = workspace(client, PAYER)
    review = shown.pop("amendment_comparison")
    assert shown == off
    assert set(review) == {"current", "proposed", "changed_terms"}
    for label, version in zip(("current", "proposed"), stored["versions"]):
        side = review[label]
        assert side["version"] == version["version"]
        assert side["effective_from"] == version["effective_from"]
        assert side["effective_through"] == version["effective_through"]
        assert side["terms"]["price_cents"] == version["price_cents"]
        assert side["terms"]["allowance_count"] == version["allowance_count"]
        assert side["pricing_disclosure"] == version["pricing_disclosure"]
    assert review["changed_terms"] == ({
        "price_cents": {"from": 12000, "to": 16000}, "allowance_count": {"from": 4, "to": 6}
    } if price != 12000 else {})
    assert "amendment_comparison" not in workspace(client, TRAINER)[0]
    assert workspace(client, "rider_b") == []
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert workspace(client, PAYER) == [off]
    assert db[tba.AGREEMENTS].find_one(key) == stored


def test_different_payers_never_receive_each_others_terms(client, db, agreement, monkeypatch):
    # A retained proposal from the existing writer, where a version can change parties.
    first, following = agreement
    ok(client.post(ROOT, headers=h(TRAINER), json=terms(
        request_id="new-payer-amendment", program_id=first["program_id"], agreement_id=first["agreement_id"],
        payer_user_id="rider_b", beneficiary={"kind": "rider", "id": "r_b"},
        effective_from=following.isoformat(), price_cents=32123, allowance_count=9,
    )))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes")
    for payer, visible_version, visible_price in ((PAYER, 1, 12000), ("rider_b", 2, 32123)):
        row, = workspace(client, payer)
        assert "amendment_comparison" not in row
        assert [(v["version"], v["price_cents"]) for v in row["versions"]] == [(visible_version, visible_price)]
