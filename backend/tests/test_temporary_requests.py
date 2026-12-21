"""FF-46-R005 guided temporary requests (core/temporary_requests.py, founder
decision QR-077) behind PROVIDER_FEATURES=temporary_requests. Real
application, normal JWT, test DB."""
import pytest

from core.auth import create_token

BARN = "tr-barn"
OWNER, MANAGER, TRAINER, GROOM, KID, OUTSIDER, VET = (
    "tr-owner", "tr-manager", "tr-trainer", "tr-groom", "tr-kid", "tr-outsider", "tr-vet")
CARE_COLLECTIONS = ("tasks", "task_completions", "medication_logs", "care_preparations", "care_instructions")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "temporary_requests")


def headers(uid, role, barn=BARN):
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


ROLES = {OWNER: "horse_owner", MANAGER: "barn_manager", TRAINER: "trainer", GROOM: "groom",
         KID: "horse_owner", OUTSIDER: "horse_owner", VET: "veterinarian"}


def h(uid):
    return headers(uid, ROLES[uid])


def seed(db):
    db.barns.insert_one({"id": BARN, "name": "Temp Barn", "status": "active"})
    for uid, role in ROLES.items():
        extra = {"minor_status": "minor_13_to_17"} if uid == KID else {}
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.horses.insert_many([
        {"id": "tr-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER, "trainer_id": TRAINER},
        {"id": "tr-h-kid", "barn_id": BARN, "name": "Pony", "owner_id": KID},
        {"id": "tr-h-mgr", "barn_id": BARN, "name": "Boss", "owner_id": MANAGER},
    ])
    db.horse_provider_assignments.insert_one({"id": "tr-hpa", "horse_id": "tr-h1", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    db.horse_documents.insert_many([
        {"id": "tr-doc", "horse_id": "tr-h1", "barn_id": BARN, "status": "uploaded", "title": "Rehab plan"},
        {"id": "tr-doc-other", "horse_id": "tr-h-mgr", "barn_id": BARN, "status": "uploaded", "title": "Other"},
        {"id": "tr-doc-archived", "horse_id": "tr-h1", "barn_id": BARN, "status": "uploaded", "title": "Old",
         "archived_at": "2030-01-01T00:00:00+00:00"},
    ])
    return db


def body(**over):
    out = {"kind": "service", "requested": "Hand walking twice a day", "start_date": "2030-03-01",
           "end_date": "2030-03-14", "instructions": "Ten minutes each, on the hard standing",
           "afterward": {"mode": "arrangement", "arrangement": "Back to normal turnout"}}
    out.update(over)
    return out


def create(client, uid=OWNER, horse="tr-h1", **over):
    return client.post(f"/api/horses/{horse}/temporary-requests", headers=h(uid), json=body(**over))


def decide(client, uid, rid, horse="tr-h1", **payload):
    return client.post(f"/api/horses/{horse}/temporary-requests/{rid}/decision", headers=h(uid), json=payload)


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert client.post("/api/horses/tr-h1/temporary-requests", headers=h(OWNER), json={"x": 1}).status_code == 404
    assert client.get("/api/service-provider/temporary-requests", headers=h(VET)).status_code == 404


def test_the_capabilities_read_tells_off_from_a_horse_that_is_not_there(client, isolated_app_database, monkeypatch):
    seed(isolated_app_database)
    for names, on in (("", False), ("service_openings", False), ("service_openings,temporary_requests", True)):
        monkeypatch.setenv("PROVIDER_FEATURES", names)
        for who in (OWNER, MANAGER, GROOM, VET):
            r = client.get("/api/temporary-requests/capabilities", headers=h(who))
            assert (r.status_code, r.json()) == (200, {"available": on}), (names, who)
        # The horse's own read cannot say: it is 404 for a horse that isn't there, switched on or off.
        assert client.get("/api/horses/no-such-horse/temporary-requests", headers=h(OWNER)).status_code == 404


def test_the_owner_asks_and_the_manager_makes_the_arrangement_clear(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    r = create(client, provider_user_id=VET, document_ids=["tr-doc"])
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["status"] == "pending" and row["phase"] is None
    assert row["documents"] == [{"id": "tr-doc", "title": "Rehab plan"}]
    assert row["afterward_requested"] == {"mode": "arrangement", "arrangement": "Back to normal turnout"}
    assert client.get("/api/service-provider/temporary-requests", headers=h(VET)).json()["items"] == []
    r = decide(client, MANAGER, row["id"], decision="approve", end_date="2030-03-21",
               approved_arrangement="Walking to 21 March, then normal turnout from 22 March")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "approved" and out["phase"] == "upcoming"
    assert out["decision"]["approved_dates"] == {"start_date": "2030-03-01", "end_date": "2030-03-21"}
    assert out["requested_dates"]["end_date"] == "2030-03-14"   # the request itself is kept as asked
    seen = client.get("/api/service-provider/temporary-requests", headers=h(VET)).json()["items"]
    assert [x["id"] for x in seen] == [row["id"]]
    assert "decision" not in seen[0] and MANAGER not in str(seen[0])     # who decided stays in the barn
    assert seen[0]["approved_arrangement"].startswith("Walking to 21 March")
    db.horse_provider_assignments.update_one({"id": "tr-hpa"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/service-provider/temporary-requests", headers=h(VET)).json()["items"] == []
    assert db.audit_log.count_documents({"action": {"$regex": "^temporary_request\\."}}) == 2


def test_reaching_the_end_date_restores_nothing_and_completes_nothing(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    before = db.horses.find_one({"id": "tr-h1"}, {"_id": 0})
    rid = create(client).json()["id"]
    r = decide(client, TRAINER, rid, decision="approve", approved_arrangement="Walking, then turnout")
    assert r.status_code == 200
    db.temporary_requests.update_one({"id": rid}, {"$set": {"decision.approved_dates": {
        "start_date": "2020-01-01", "end_date": "2020-01-10"}}})       # time passes
    out = client.get("/api/horses/tr-h1/temporary-requests", headers=h(OWNER)).json()["items"][0]
    assert out["phase"] == "ended" and "Nothing was restored or marked done" in out["note"]
    assert "completed" not in out and out["status"] == "approved"
    assert db.horses.find_one({"id": "tr-h1"}, {"_id": 0}) == before
    for name in CARE_COLLECTIONS:
        assert db[name].count_documents({}) == 0, name


def test_a_care_change_goes_to_care_approval_and_is_never_approved_here(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client, kind="care_change", requested="Soaked hay for two weeks").json()["id"]
    r = decide(client, MANAGER, rid, decision="approve", approved_arrangement="Soaked hay")
    assert r.status_code == 422 and "care approval" in r.json()["detail"]
    out = decide(client, MANAGER, rid, decision="send_to_care_approval").json()
    assert out["status"] == "care_approval_needed" and out["phase"] is None
    assert "care plan" in out["note"]
    for name in CARE_COLLECTIONS:
        assert db[name].count_documents({}) == 0, name


@pytest.mark.parametrize("who,status", [(GROOM, 403), (OUTSIDER, 403), (VET, 403), (OWNER, 403)])
def test_only_the_manager_or_the_horses_trainer_decides(client, isolated_app_database, enabled, who, status):
    seed(isolated_app_database)
    rid = create(client).json()["id"]
    r = decide(client, who, rid, decision="approve", approved_arrangement="x")
    assert r.status_code == status, r.text


def test_another_barns_manager_cannot_reach_the_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client).json()["id"]
    db.users.insert_one({"id": "tr-other", "barn_id": "tr-elsewhere", "role": "barn_manager",
                         "account_status": "active", "role_status": "active"})
    r = client.post(f"/api/horses/tr-h1/temporary-requests/{rid}/decision",
                    headers=headers("tr-other", "barn_manager", "tr-elsewhere"),
                    json={"decision": "approve", "approved_arrangement": "x"})
    assert r.status_code == 404


def test_a_co_owner_who_manages_another_barn_does_not_decide(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client).json()["id"]
    db.users.insert_one({"id": "tr-coowner", "barn_id": "tr-elsewhere", "role": "barn_manager",
                         "account_status": "active", "role_status": "active"})
    db.horses.update_one({"id": "tr-h1"}, {"$set": {"secondary_owner_ids": ["tr-coowner"]}})
    r = client.post(f"/api/horses/tr-h1/temporary-requests/{rid}/decision",
                    headers=headers("tr-coowner", "barn_manager", "tr-elsewhere"),
                    json={"decision": "approve", "approved_arrangement": "x"})
    assert r.status_code == 403


def test_the_requester_never_decides_their_own_request(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = create(client, uid=MANAGER, horse="tr-h-mgr").json()["id"]
    assert decide(client, MANAGER, rid, horse="tr-h-mgr", decision="approve",
                  approved_arrangement="x").status_code == 403


def test_a_decision_needs_its_words_and_happens_once(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = create(client).json()["id"]
    assert decide(client, MANAGER, rid, decision="approve").status_code == 422
    assert decide(client, MANAGER, rid, decision="decline").status_code == 422
    assert decide(client, MANAGER, rid, decision="pause").status_code == 422
    assert decide(client, MANAGER, rid, decision="approve", approved_arrangement="ok",
                  end_date="2029-01-01").status_code == 422
    assert decide(client, MANAGER, rid, decision="decline", reason="Arena works that fortnight").status_code == 200
    assert decide(client, TRAINER, rid, decision="approve", approved_arrangement="x").status_code == 409


def test_only_the_requester_withdraws_and_only_while_pending(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = create(client).json()["id"]
    url = f"/api/horses/tr-h1/temporary-requests/{rid}/withdraw"
    assert client.post(url, headers=h(MANAGER)).status_code == 409
    r = client.post(url, headers=h(OWNER))
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"
    assert decide(client, MANAGER, rid, decision="approve", approved_arrangement="x").status_code == 409


@pytest.mark.parametrize("over", [
    {"end_date": "2030-02-01"},                                     # ends before it starts
    {"start_date": "3030-01-01", "end_date": "3030-02-01"},         # far future
    {"afterward": {"mode": "arrangement", "arrangement": " "}},     # nothing said about afterwards
    {"afterward": {"mode": "restore"}},                             # no silent restore mode
    {"kind": "dose"},
    {"provider_user_id": "tr-nobody"},                              # no grant for this horse
    {"kind": "care_change", "provider_user_id": VET},
    {"document_ids": ["tr-doc-other"]},                             # another horse's document
    {"document_ids": ["tr-doc-archived"]},                          # archived, though still "uploaded"
])
def test_what_a_request_must_carry(client, isolated_app_database, enabled, over):
    db = seed(isolated_app_database)
    assert create(client, **over).status_code == 422
    assert db.temporary_requests.count_documents({}) == 0


def test_staff_review_afterward_is_a_valid_request(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    r = create(client, afterward={"mode": "staff_review"})
    assert r.status_code == 201 and r.json()["afterward_requested"] == {"mode": "staff_review", "arrangement": None}


@pytest.mark.parametrize("who,horse,status", [
    (KID, "tr-h-kid", 403),       # a minor's request isn't made from their own account
    (OUTSIDER, "tr-h1", 403),     # not the owner; no health:read
    (GROOM, "tr-h1", 403),        # staff read, but only the owner asks
    (VET, "tr-h1", 403),          # providers use their own route
])
def test_who_may_ask(client, isolated_app_database, enabled, who, horse, status):
    db = seed(isolated_app_database)
    assert create(client, uid=who, horse=horse).status_code == status
    assert db.temporary_requests.count_documents({}) == 0


def test_staff_read_the_horse_list_and_providers_do_not(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    create(client)
    assert len(client.get("/api/horses/tr-h1/temporary-requests", headers=h(GROOM)).json()["items"]) == 1
    assert client.get("/api/horses/tr-h1/temporary-requests", headers=h(VET)).status_code == 403
    assert client.get("/api/service-provider/temporary-requests", headers=h(OWNER)).status_code == 403


def test_a_custodian_the_owner_removed_cannot_read_or_decide(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client).json()["id"]
    db.horses.update_one({"id": "tr-h1"}, {"$set": {"removed_custodian_user_ids": [MANAGER, TRAINER]}})
    for who in (MANAGER, TRAINER):
        assert client.get("/api/horses/tr-h1/temporary-requests", headers=h(who)).status_code == 404
        assert decide(client, who, rid, decision="approve", approved_arrangement="x").status_code == 404


def test_the_barn_owner_reads_and_decides(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "tr-bo", "barn_id": BARN, "role": "barn_owner", "account_status": "active",
                         "role_status": "active"})
    rid = create(client).json()["id"]
    bo = headers("tr-bo", "barn_owner")
    assert len(client.get("/api/horses/tr-h1/temporary-requests", headers=bo).json()["items"]) == 1
    r = client.post(f"/api/horses/tr-h1/temporary-requests/{rid}/decision", headers=bo,
                    json={"decision": "approve", "approved_arrangement": "Walking, then turnout"})
    assert r.status_code == 200, r.text


def test_the_horses_trainer_decides_only_from_the_horses_barn(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client).json()["id"]
    db.users.update_one({"id": TRAINER}, {"$set": {"barn_id": "tr-elsewhere"}})
    r = client.post(f"/api/horses/tr-h1/temporary-requests/{rid}/decision",
                    headers=headers(TRAINER, "trainer", "tr-elsewhere"),
                    json={"decision": "approve", "approved_arrangement": "x"})
    assert r.status_code == 404


def test_approving_after_the_end_date_has_passed_is_refused(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    rid = create(client, start_date="2020-01-01", end_date="2020-01-10").json()["id"]
    assert decide(client, MANAGER, rid, decision="approve", approved_arrangement="x").status_code == 422
    assert decide(client, MANAGER, rid, decision="approve", approved_arrangement="x",
                  start_date="2030-01-01", end_date="2030-01-10").status_code == 200


def test_a_ledger_granted_provider_can_be_named_and_reads_it(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_provider_assignments.delete_one({"id": "tr-hpa"})
    db.horse_access_grants.insert_one({"id": "tr-lg", "horse_id": "tr-h1", "barn_id": BARN,
                                       "grant_type": "ledger_view", "category": "provider",
                                       "grantee_user_id": VET, "status": "active"})
    rid = create(client, provider_user_id=VET).json()["id"]
    decide(client, MANAGER, rid, decision="approve", approved_arrangement="ok")
    assert [x["id"] for x in client.get("/api/service-provider/temporary-requests",
                                        headers=h(VET)).json()["items"]] == [rid]


def test_a_disabled_barn_hides_requests_from_the_provider(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client, provider_user_id=VET).json()["id"]
    decide(client, MANAGER, rid, decision="approve", approved_arrangement="ok")
    db.users.update_one({"id": VET}, {"$set": {"barn_id": "tr-vet-home"}})
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    r = client.get("/api/service-provider/temporary-requests", headers=headers(VET, "veterinarian", "tr-vet-home"))
    assert r.status_code in (200, 403) and (r.status_code == 403 or r.json()["items"] == [])


def test_a_badly_formed_stored_decision_is_not_a_500(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client).json()["id"]
    db.temporary_requests.update_one({"id": rid}, {"$set": {"status": "approved", "decision": "junk"}})
    r = client.get("/api/horses/tr-h1/temporary-requests", headers=h(OWNER))
    assert r.status_code == 200 and r.json()["items"][0]["phase"] is None


# --- what the owner's form may offer (GET .../temporary-requests/options) -------------------------------------------

def options(client, uid=OWNER, horse="tr-h1"):
    return client.get(f"/api/horses/{horse}/temporary-requests/options", headers=h(uid))


def person(db, uid, role, **extra):
    db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(), "email_verified": True,
                         "email": uid + "@example.invalid", "account_status": "active", "role_status": "active",
                         **extra})


def test_the_form_is_offered_only_while_on_and_only_to_the_owner(client, isolated_app_database, monkeypatch):
    seed(isolated_app_database)
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    assert options(client).status_code == 404
    monkeypatch.setenv("PROVIDER_FEATURES", "temporary_requests")
    assert {who: options(client, who).status_code for who in (OWNER, MANAGER, GROOM, OUTSIDER, VET)} == {
        OWNER: 200, MANAGER: 403, GROOM: 403, OUTSIDER: 403, VET: 403}
    assert options(client, horse="no-such-horse").status_code == 404


def test_every_provider_the_form_offers_is_one_a_request_may_name_and_no_other(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    for uid in ("tr-practice", "tr-directory", "tr-unproven", "tr-ledger", "tr-ended", "tr-suspended", "tr-removed",
                "tr-old-barn"):
        person(db, uid, "veterinarian")
    person(db, "tr-nameless", "farrier", full_name="")
    db.users.update_one({"id": "tr-unproven"}, {"$set": {"email_verified": False}})
    db.users.update_one({"id": "tr-suspended"}, {"$set": {"account_status": "suspended"}})
    db.horses.update_one({"id": "tr-h1"}, {"$set": {"removed_custodian_user_ids": ["tr-removed"]}})
    db.service_providers.insert_many([
        {"id": sp, "barn_id": BARN, "name": sp, "email": uid + "@example.invalid", "status": "active"}
        for sp, uid in (("sp-1", "tr-directory"), ("sp-2", "tr-unproven"))])
    on_horse = {"horse_id": "tr-h1", "barn_id": BARN, "category": "vet", "status": "active"}
    db.horse_provider_assignments.insert_many([
        {**on_horse, "id": "a1", "provider_user_ids": ["tr-practice", GROOM]},       # a groom is no provider
        {**on_horse, "id": "a2", "provider_id": "sp-1"}, {**on_horse, "id": "a3", "provider_id": "sp-2"},
        {**on_horse, "id": "a4", "provider_user_id": "tr-ended", "status": "archived"},
        {**on_horse, "id": "a5", "provider_user_id": "tr-suspended"},
        {**on_horse, "id": "a6", "provider_user_id": "tr-removed"},
        {**on_horse, "id": "a7", "provider_user_id": "tr-nameless", "category": "farrier"},
        {**on_horse, "id": "a8", "provider_user_id": "tr-old-barn", "barn_id": "elsewhere"}])   # left by a move
    db.horse_access_grants.insert_one({"id": "g1", "horse_id": "tr-h1", "barn_id": BARN, "grant_type": "ledger_view",
                                       "category": "provider", "grantee_user_id": "tr-ledger", "status": "active"})
    offered = options(client).json()["providers"]
    assert offered == [{"id": "tr-nameless", "name": "A provider with no name"}] + [
        {"id": uid, "name": uid.title()} for uid in ("tr-directory", "tr-ledger", "tr-practice", VET)]
    made = [create(client, provider_user_id=p["id"]) for p in offered]
    assert [r.status_code for r in made] == [201] * 5
    assert [r.json()["provider_name"] for r in made] == [p["name"] for p in offered]
    for uid in (GROOM, "tr-unproven", "tr-ended", "tr-suspended", "tr-removed", "tr-old-barn"):
        assert create(client, provider_user_id=uid).status_code == 422, uid


def test_the_form_offers_the_horses_own_uploaded_documents(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_documents.insert_many([
        {"id": "tr-doc-waiting", "horse_id": "tr-h1", "barn_id": BARN, "status": "upload_pending", "title": "Waiting"},
        {"id": "tr-doc-old-barn", "horse_id": "tr-h1", "barn_id": "elsewhere", "status": "uploaded",
         "title": "Before"}])
    out = options(client).json()
    assert out["documents"] == [{"id": "tr-doc", "title": "Rehab plan"}]
    assert (out["max_documents"], out["more_documents"]) == (10, False)
    assert create(client, document_ids=["tr-doc"]).status_code == 201
    for doc in ("tr-doc-waiting", "tr-doc-old-barn", "tr-doc-archived", "tr-doc-other"):
        assert create(client, document_ids=[doc]).status_code == 422, doc


def test_a_long_document_list_is_cut_to_the_newest_and_says_so(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    db.horse_documents.insert_many([
        {"id": f"tr-many-{i:03}", "horse_id": "tr-h1", "barn_id": BARN, "status": "uploaded", "title": f"Doc {i}",
         "created_at": f"2030-01-01T00:{i // 60:02}:{i % 60:02}+00:00"} for i in range(100)])
    out = options(client).json()     # these, and the seeded one with no date, which sorts last
    assert out["more_documents"] is True and len(out["documents"]) == 100
    assert out["documents"][0]["id"] == "tr-many-099" and "tr-doc" not in {d["id"] for d in out["documents"]}


def test_after_a_move_the_old_barns_provider_reads_nothing_of_the_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)

    def read():
        return [x["id"] for x in client.get("/api/service-provider/temporary-requests", headers=h(VET)).json()["items"]]

    rid = create(client, provider_user_id=VET).json()["id"]
    decide(client, MANAGER, rid, decision="approve", approved_arrangement="ok")
    assert read() == [rid]
    db.horses.update_one({"id": "tr-h1"}, {"$set": {"barn_id": "tr-new-barn"}})   # the assignment stays, as in a move
    assert read() == []
    db.horse_provider_assignments.insert_one({"id": "tr-hpa-2", "horse_id": "tr-h1", "barn_id": "tr-new-barn",
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    assert read() == []          # the new barn has them too, but the request was the old barn's
    db.temporary_requests.update_one({"id": rid}, {"$set": {"barn_id": "tr-new-barn"}})
    assert read() == [rid]
    # A request the new barn approved can name them while their only assignment left is the old barn's.
    db.horse_provider_assignments.delete_one({"id": "tr-hpa-2"})
    assert read() == []


def test_a_provider_the_owner_removes_stops_reading_an_approved_request(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    rid = create(client, provider_user_id=VET).json()["id"]
    decide(client, MANAGER, rid, decision="approve", approved_arrangement="ok")

    def read():
        return [x["id"] for x in client.get("/api/service-provider/temporary-requests", headers=h(VET)).json()["items"]]

    assert read() == [rid]
    db.horses.update_one({"id": "tr-h1"}, {"$set": {"removed_custodian_user_ids": [VET]}})   # the assignment stays
    assert read() == []
    assert create(client, provider_user_id=VET).status_code == 422
    db.horses.update_one({"id": "tr-h1"}, {"$set": {"secondary_owner_ids": [VET]}})   # an owner is never fenced out
    assert read() == [rid]


# OwnerTemporaryRequestSubmission.jsx WHY_NOT: a refused send says what the form says.
WORDS = {
    "minor": "A temporary request can't be made from an account for someone under 18. Ask the barn about what your "
             "horse needs.",
    "age_unknown": "A temporary request can't be made here, because we can't confirm your age. Ask the barn about what "
                   "your horse needs.",
}


def test_someone_who_would_be_refused_is_told_why_and_offered_nothing(client, isolated_app_database, enabled,
                                                                      monkeypatch):
    db = seed(isolated_app_database)
    person(db, "tr-rider", "rider")                                        # no age on record anywhere
    person(db, "tr-unsaid", "horse_owner", minor_status="unknown")
    person(db, "tr-band", "rider", minor_status="unknown")                 # only the barn's profile says 13 to 17
    db.student_profiles.insert_one({"id": "sp-band", "barn_id": BARN, "linked_user_id": "tr-band", "status": "active",
                                    "display_name": "Band", "minor_status": "minor_13_to_17"})
    for uid, role in (("tr-rider", "rider"), ("tr-unsaid", "horse_owner"), ("tr-band", "rider")):
        db.horses.insert_one({"id": f"h-{uid}", "barn_id": BARN, "name": "Dot", "owner_id": uid})
        monkeypatch.setitem(ROLES, uid, role)
    for horse in ("tr-h-kid", "h-tr-rider", "h-tr-unsaid", "h-tr-band"):   # each has a provider and a document to offer
        db.horse_provider_assignments.insert_one({"id": f"a-{horse}", "horse_id": horse, "barn_id": BARN,
                                                  "provider_user_id": VET, "status": "active", "category": "vet"})
        db.horse_documents.insert_one({"id": f"d-{horse}", "horse_id": horse, "barn_id": BARN, "status": "uploaded",
                                       "title": "Rehab plan"})
    nothing = {"providers": [], "documents": [], "more_documents": False, "max_documents": 10}
    for uid, horse, why in ((KID, "tr-h-kid", "minor"), ("tr-rider", "h-tr-rider", "age_unknown"),
                            ("tr-unsaid", "h-tr-unsaid", "age_unknown"), ("tr-band", "h-tr-band", "minor")):
        assert options(client, uid, horse).json() == {"horse_id": horse, "may_ask": False, "why_not": why, **nothing}
        refused = create(client, uid, horse)
        assert (refused.status_code, refused.json()["detail"]) == (403, WORDS[why]), uid   # the form's own words
    # An owner with no age on record, and nothing that says they're a minor, is an adult to the server.
    assert options(client).json()["may_ask"] is True


def test_where_only_known_minors_are_stopped_no_age_may_ask(client, isolated_app_database, enabled, monkeypatch):
    from core import hlc_features
    db = seed(isolated_app_database)
    person(db, "tr-rider", "rider")
    db.horses.insert_one({"id": "h-rider", "barn_id": BARN, "name": "Dot", "owner_id": "tr-rider"})
    monkeypatch.setitem(ROLES, "tr-rider", "rider")
    monkeypatch.setattr(hlc_features, "known_minors_only", lambda: True)
    out = options(client, "tr-rider", "h-rider").json()
    assert (out["may_ask"], out["why_not"]) == (True, None)
    assert create(client, "tr-rider", "h-rider").status_code == 201
    assert options(client, KID, "tr-h-kid").json()["why_not"] == "minor"
    assert create(client, KID, "tr-h-kid").status_code == 403


def test_the_named_providers_name_is_read_while_that_account_is_current(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert create(client, provider_user_id=VET).json()["provider_name"] == "Tr-Vet"
    assert "provider_name" not in create(client).json()
    for who in (OWNER, MANAGER, GROOM):
        rows = client.get("/api/horses/tr-h1/temporary-requests", headers=h(who)).json()["items"]
        assert [r.get("provider_name") for r in rows] == [None, "Tr-Vet"], who
    db.users.update_one({"id": VET}, {"$set": {"account_status": "suspended"}})
    rows = client.get("/api/horses/tr-h1/temporary-requests", headers=h(OWNER)).json()["items"]
    assert [(r["provider_user_id"], r.get("provider_name")) for r in rows] == [(None, None), (VET, None)]
