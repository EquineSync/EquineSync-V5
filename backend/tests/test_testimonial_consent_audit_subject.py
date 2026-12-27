"""FF-43-R005 (media use consent and withdrawal), plan PR 3 (a): every audit row of a testimonial consent names the
person it is about. PROVIDER_FEATURES=testimonial_consents, as for every route here.

The person's and a guardian's actions (sign, decline, revoke) answer with the party view, which leaves the record's
ids out on purpose (core/testimonial_consents._party_view). The route built its audit row from that view, so
``metadata.subject_user_id`` was null on exactly the rows a person or guardian wrote. It now reads the record's own
subject. The party's answer is unchanged.

A data fix, with no new switch: the routes answer 404 while the feature's own switch is off.
"""
from __future__ import annotations

import pytest

from routes.testimonial_consents import ReasonIn
from test_testimonial_consents import ADULT, KID, MINE, PARENT, STAFF, URL, ask, enabled, h, seed, sign  # noqa: F401

pytestmark = pytest.mark.usefixtures("enabled")   # PROVIDER_FEATURES=testimonial_consents, as in that file


def _subjects(db, action):
    """The subject each audit row of this action names, in the order written."""
    return [row.get("metadata", {}).get("subject_user_id")
            for row in db.audit_log.find({"action": f"testimonial_consent.{action}"}).sort("ts", 1)]


def test_the_person_signing_is_named_on_the_signed_row(client, isolated_app_database):
    db = seed(isolated_app_database)
    row = ask(client).json()
    assert sign(client, row, ADULT).status_code == 200
    assert _subjects(db, "signed") == [ADULT]


def test_a_minor_and_their_guardian_each_write_a_signed_row_naming_the_minor(client, isolated_app_database):
    db = seed(isolated_app_database)
    row = ask(client, subject=KID).json()
    assert sign(client, row, KID).status_code == 200
    done = sign(client, row, PARENT)
    assert (done.status_code, done.json()["status"]) == (200, "active")
    signed = list(db.audit_log.find({"action": "testimonial_consent.signed"}).sort("ts", 1))
    assert [(r["actor_user_id"], r["metadata"].get("subject_user_id")) for r in signed] == [(KID, KID), (PARENT, KID)]


def test_a_decline_names_the_person(client, isolated_app_database):
    db = seed(isolated_app_database)
    row = ask(client).json()
    declined = client.post(f"{MINE}/{row['id']}/decline", headers=h(ADULT),
                           json=ReasonIn(reason="Not this year").model_dump())
    assert (declined.status_code, declined.json()["status"]) == (200, "declined")
    assert _subjects(db, "declined") == [ADULT]


def test_a_revocation_by_the_person_or_a_guardian_names_the_person_it_is_about(client, isolated_app_database):
    db = seed(isolated_app_database)
    adult = ask(client).json()
    sign(client, adult, ADULT)
    assert client.post(f"{MINE}/{adult['id']}/revoke", headers=h(ADULT), json={}).status_code == 200
    kid = ask(client, subject=KID, testimonial="The app keeps my lessons straight.").json()
    sign(client, kid, KID)
    sign(client, kid, PARENT)
    assert client.post(f"{MINE}/{kid['id']}/revoke", headers=h(PARENT), json={}).status_code == 200
    assert _subjects(db, "revoked") == [ADULT, KID]


def test_staff_rows_still_name_the_person(client, isolated_app_database):
    db = seed(isolated_app_database)
    first = ask(client).json()
    second = ask(client, testimonial="Second ask.").json()
    sign(client, second, ADULT)
    assert client.post(f"{URL}/{first['id']}/withdraw", headers=h(STAFF), json={}).status_code == 200
    revoked = client.post(f"{URL}/{second['id']}/revoke", headers=h(STAFF), json={"reason": "Asked by email"})
    assert revoked.status_code == 200, revoked.text
    assert (_subjects(db, "requested"), _subjects(db, "withdrawn"), _subjects(db, "revoked")) == (
        [ADULT, ADULT], [ADULT], [ADULT])


def test_the_partys_answer_still_names_no_one(client, isolated_app_database):
    seed(isolated_app_database)
    row = ask(client).json()
    done = sign(client, row, ADULT).json()
    assert "subject_user_id" not in done and "requested_by" not in done
