"""FF-06-R008-B: three rules of an owner's correction request that the mutant run at 93e43780 found no test for.

Each had a test that passed without it, because something else gave the same answer:
- a provider's result asked about at a version that isn't its latest was refused 409, and so was a second ask about an
  entry already waiting, and the test read the status only;
- the barn's list reads requests still open, and then keeps only those again;
- a whole number past 64 bits is refused where the asked values are read, and the app also refuses, in other words, any
  write that would hold one.
They are kept in a file of their own so test_clinical_correction_requests.py, which catches the other mutants, is
unchanged. Real app and Mongo.
"""
from __future__ import annotations

import pytest

from core import clinical_correction_requests as ccr
from test_clinical_correction_requests import _ask_provider, _asked, provider_world  # noqa: F401  (a fixture)
from test_clinical_corrections import _as, _injury, _seed, _vet, switched_on  # noqa: F401  (a fixture)


def test_a_providers_result_is_asked_about_only_at_its_latest_version_and_the_refusal_says_so(client, provider_world):
    """An ask names the version of the result the owner read. Any other is refused as changed, in those words, with
    nobody else's request waiting on it: the refusal is this rule's own."""
    db, visit_id = provider_world
    for version in (2, 0):
        refused = _ask_provider(client, visit_id, version=version)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == ccr.RESULT_CHANGED
    assert db[ccr.COLLECTION].count_documents({}) == 0
    assert _ask_provider(client, visit_id, version=1).status_code == 201


def test_the_barns_list_holds_its_open_requests_however_many_were_answered_since(client, isolated_app_database,
                                                                               switched_on):
    """The barn's one read is of the requests still open. So an open request is listed however many newer ones were
    answered: a read of every status would stop at its limit before it reached this one."""
    db = isolated_app_database
    _seed(db)
    waiting = _asked(client, _injury(client))
    row = db[ccr.COLLECTION].find_one({"id": waiting}, {"_id": 0})
    answered = [{**{k: v for k, v in row.items() if k != "operation_id"}, "id": f"answered-{n:03d}",
                 "status": ccr.DECLINED, "created_at": f"2099-01-01T00:00:00.{n:06d}+00:00"} for n in range(500)]
    db[ccr.COLLECTION].insert_many(answered)
    listed = client.get("/api/clinical-correction-requests", headers=_as("manager"))
    assert listed.status_code == 200, listed.text
    assert [r["id"] for r in listed.json()["requests"]] == [waiting]


@pytest.mark.parametrize("number", ["9223372036854775808", "-9223372036854775809", "1" + "0" * 400],
                         ids=["2-to-the-63", "below-minus-2-to-the-63", "400-digits"])
def test_a_whole_number_the_store_cant_hold_is_refused_in_the_requests_own_words(client, isolated_app_database,
                                                                                 switched_on, number):
    """Refused where the asked values are read, as nothing the entry could be changed to, before any write is tried.
    (Without that, the write itself would be refused as too large to store: the same status, in other words.)"""
    db = isolated_app_database
    _seed(db)
    body = ('{"collection": "vet_records", "record_id": "%s", "kind": "typed_wrong", "changes": {"cost": %s}, '
            '"reason": "The invoice says otherwise"}' % (_vet(client), number))
    refused = client.post("/api/horses/h1/clinical-correction-requests", content=body,
                          headers={**_as("owner_o"), "Content-Type": "application/json"})
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == ccr.NOTHING_ASKED
    assert db[ccr.COLLECTION].count_documents({}) == 0
