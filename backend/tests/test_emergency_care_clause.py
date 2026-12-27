"""#1597: the emergency veterinary care clause, approved 17 Dec 2026. Each barn and each trainer fills in its blanks; its
clients approve that exact version. Here: the blanks' checks and the words each choice produces, without the app."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from core import emergency_care_clause as clause
from core import emergency_vet_lists as vet_lists

ALL_IN = {"default_approval_limit": 1500, "default_approvers": ["owner", "manager"], "alternate_contact": True,
          "exclude_listed_providers": True, "include_euthanasia": True, "reimbursement_days": 30,
          "gross_negligence_exception": True, "default_after_sale": True, "printed_copy": True}
ALL_OUT = {**ALL_IN, "default_approvers": ["owner"], "alternate_contact": False, "exclude_listed_providers": False,
           "include_euthanasia": False, "gross_negligence_exception": False, "default_after_sale": False,
           "printed_copy": False}
# What validate takes today: every blank as ALL_IN fills it, with "not listed as excluded" left out (refused until the
# vet lists of #1588 exist). Each refusal test starts from it, so the blank the test changes is the only thing wrong.
VALID = {**ALL_IN, "exclude_listed_providers": False}

# The approved clause, every bracketed choice taken, with the blanks filled in as ALL_IN fills them.
APPROVED_ALL_IN = [
    "1. Owner's instructions. Owner shall record, and keep current, Owner's instructions for emergency veterinary care "
    "for each Horse in the Authorization Record in EquineSync (the \"Instructions\"). The Instructions may include: the "
    "dollar amount up to which Barn may approve emergency treatment without first reaching Owner (the \"Approval "
    "Limit\"); which of Barn's owner, manager and trainers may give that approval; Owner's preferred veterinarian; any "
    "approved or excluded veterinary providers; and any treatments that require Owner's consent. If Owner records no "
    "Instructions, the Approval Limit is $1,500 and only Barn's owner or manager may approve.",
    "2. Reaching Owner first. If a Horse needs emergency veterinary care, Barn will make reasonable efforts to contact "
    "Owner and Owner's alternate contact before approving treatment.",
    "3. When Owner cannot be reached. If Barn cannot reach Owner or the alternate contact in time to protect the Horse's "
    "life or welfare, Owner authorizes the persons named in the Instructions to call a veterinarian and approve the "
    "emergency care the attending veterinarian considers necessary, up to the Approval Limit and subject to the "
    "Instructions. If Owner's preferred veterinarian is unavailable, Barn may call another available licensed "
    "veterinarian not listed as excluded.",
    "4. Limits. Barn will not approve care above the Approval Limit, surgery, referral to an equine hospital, or "
    "euthanasia without Owner's consent, except as the Instructions allow. Barn may approve humane euthanasia only if the "
    "attending veterinarian determines in writing that it is necessary to end severe suffering, Owner and the alternate "
    "contact cannot be reached after reasonable efforts, and the Instructions permit it.",
    "5. Costs. Owner is responsible for all veterinary, transport and related costs of care given under this Section and "
    "shall reimburse Barn for any such costs Barn pays within 30 days of invoice.",
    "6. Insurance. Owner shall record in the Instructions any mortality or major-medical insurance on the Horse and the "
    "insurer's emergency contact. Barn will make reasonable efforts to notify the insurer when asked, but Owner remains "
    "responsible for meeting the policy's requirements.",
    "7. Good-faith decisions. Barn and its staff are not liable for decisions made in good faith under this Section and "
    "the Instructions, except for gross negligence or willful misconduct.",
    "8. Change of ownership. The Instructions end when the Horse is sold or otherwise changes owner. The new owner must "
    "record new Instructions; until then, Barn will treat the Horse as having none and apply the default in paragraph 1.",
    "9. EquineSync. The parties acknowledge that EquineSync only stores and displays the Instructions, does not provide "
    "veterinary care, contact a veterinarian or authorize treatment, and is not a party to this Agreement. If EquineSync "
    "is unavailable, Barn will act on the most recent Instructions it holds, including a printed copy, and this Section.",
    BARN_AND_TRAINER_BARN := (
        "10. Barn and trainer. If Owner has also approved a trainer's version of this Section for a Horse, the version "
        "Owner chooses for that Horse in EquineSync applies to it. If Owner chooses neither, the trainer's version "
        "applies, and Barn will carry out the emergency care decisions the trainer makes under it."),
]
# Paragraph 10 in a trainer's version: no blank in it, the same whatever the blanks.
BARN_AND_TRAINER_TRAINER = (
    "10. Trainer and barn. If Owner has also approved a barn's version of this Section for a Horse, the version Owner "
    "chooses for that Horse in EquineSync applies to it. If Owner chooses neither, this version applies.")


def _render(party, blanks):
    """Rendered as validate takes the blanks; "not listed as excluded" (refused until #1588's lists exist) is set after."""
    excluded = blanks.get("exclude_listed_providers") is True
    clean = clause.validate(party, {**blanks, "exclude_listed_providers": False})
    return clause.render(party, {**clean, "exclude_listed_providers": excluded})


def test_a_barn_taking_every_choice_gets_the_approved_words():
    title, paragraphs = _render("barn", ALL_IN)
    assert title == "Emergency Veterinary Care; Pre-Authorization"
    assert paragraphs == APPROVED_ALL_IN


@pytest.mark.parametrize(("flag", "words"), [
    ("alternate_contact", ["contact Owner and Owner's alternate contact before", "reach Owner or the alternate contact in time"]),
    ("exclude_listed_providers", ["licensed veterinarian not listed as excluded."]),
    ("include_euthanasia", ["may approve humane euthanasia only if"]),
    ("gross_negligence_exception", [", except for gross negligence or willful misconduct."]),
    ("default_after_sale", ["having none and apply the default in paragraph 1."]),
    ("printed_copy", ["it holds, including a printed copy, and this Section."]),
])
def test_each_choice_adds_its_words_and_leaving_it_out_leaves_a_whole_sentence(flag, words):
    on = " ".join(_render("barn", {**ALL_OUT, flag: True})[1])
    off = " ".join(_render("barn", ALL_OUT)[1])
    for w in words:
        assert w in on and w not in off
    assert "  " not in off and " ." not in off and ",," not in off


def test_without_an_alternate_contact_the_euthanasia_paragraph_names_the_owner_only():
    text = " ".join(_render("barn", {**ALL_OUT, "include_euthanasia": True})[1])
    assert "Owner cannot be reached after reasonable efforts" in text and "alternate" not in text


@pytest.mark.parametrize(("roles", "words"), [
    (["owner"], "only Barn's owner may approve."),
    (["trainers", "owner"], "only Barn's owner or trainers may approve."),
    (["manager", "trainers", "owner"], "only Barn's owner, manager or trainers may approve."),
])
def test_the_default_approvers_are_named_in_the_clauses_order(roles, words):
    assert _render("barn", {**ALL_OUT, "default_approvers": roles})[1][0].endswith(words)


@pytest.mark.parametrize(("amount", "words"), [(1500, "$1,500"), (250.5, "$250.50"), (1_000_000, "$1,000,000")])
def test_the_default_approval_limit_reads_as_dollars(amount, words):
    assert f"the Approval Limit is {words} and" in _render("barn", {**ALL_OUT, "default_approval_limit": amount})[1][0]


@pytest.mark.parametrize("blanks", [ALL_IN, ALL_OUT], ids=["all-in", "all-out"])
def test_where_a_barn_and_a_trainer_both_have_a_version_the_owner_chooses_which_for_the_horse_and_otherwise_the_trainers(blanks):
    """Paragraph 10 (#1597), TEMPLATE_VERSION 2026-12-20: which version applies to a horse a barn and a trainer both
    care for. The owner chooses it for the horse in EquineSync (the horse's emergency veterinary authorization, which
    staff read); where they choose neither, the trainer's, since the trainer makes the care decisions and the barn
    carries them out. 2026-12-18 had the owner name it in the Instructions' free text."""
    assert clause.TEMPLATE_VERSION == "2026-12-20"
    barn = _render("barn", blanks)[1]
    trainer = _render("trainer", {k: v for k, v in blanks.items() if k != "default_approvers"})[1]
    assert len(barn) == len(trainer) == 10
    assert barn[9] == BARN_AND_TRAINER_BARN
    assert trainer[9] == BARN_AND_TRAINER_TRAINER


def test_one_day_reads_as_one_day():
    assert "within 1 day of invoice." in _render("barn", {**ALL_OUT, "reimbursement_days": 1})[1][4]


def test_a_trainers_version_names_the_trainer():
    blanks = {k: v for k, v in ALL_IN.items() if k != "default_approvers"}
    title, paragraphs = _render("trainer", blanks)
    text = " ".join(paragraphs)
    assert "Barn" not in text
    assert "which of" not in text                                       # no barn roles to choose among
    assert paragraphs[0].endswith("the Approval Limit is $1,500 and only Trainer may approve.")
    assert "Trainer and Trainer's staff are not liable" in paragraphs[6]
    assert paragraphs[8].endswith("on the most recent Instructions Trainer holds, including a printed copy, and this Section.")
    assert clause.validate("trainer", {**blanks, "exclude_listed_providers": False,
                                       "default_approvers": ["trainer"]})["default_approvers"] == ["trainer"]


@pytest.mark.parametrize("change", [
    {"default_approval_limit": 0}, {"default_approval_limit": -5}, {"default_approval_limit": 1_000_000.01},
    {"default_approval_limit": 10.005}, {"default_approval_limit": float("inf")}, {"default_approval_limit": float("nan")},
    {"default_approval_limit": "1500"}, {"default_approval_limit": True},
    {"reimbursement_days": 0}, {"reimbursement_days": 366}, {"reimbursement_days": 30.0}, {"reimbursement_days": "30"},
    {"reimbursement_days": True},
    {"default_approvers": []}, {"default_approvers": ["vet"]}, {"default_approvers": ["owner", "owner"]},
    {"default_approvers": "owner"},
    {"printed_copy": "yes"}, {"include_euthanasia": 1}, {"alternate_contact": None},
    {"surprise": True},
], ids=lambda c: f"{next(iter(c))}={next(iter(c.values()))!r}")
def test_a_blank_filled_in_wrongly_is_refused(change):
    clause.validate("barn", VALID)                          # the base is taken: only the changed blank is wrong
    with pytest.raises(HTTPException) as refused:
        clause.validate("barn", {**VALID, **change})
    assert refused.value.status_code == 422


def test_not_listed_as_excluded_waits_for_the_vet_lists(monkeypatch):
    """The approved table: that blank applies once the lists of approved and excluded vets (#1588) exist. Until then
    (CARE_EMERGENCY_VET_LISTS_ENABLED off) it is never offered, is stored as left out, and a version can't take it."""
    monkeypatch.delenv(vet_lists.ENV, raising=False)
    assert clause.validate("barn", {**ALL_IN, "exclude_listed_providers": False})["exclude_listed_providers"] is False
    without = {k: v for k, v in ALL_IN.items() if k != "exclude_listed_providers"}
    assert clause.validate("barn", without)["exclude_listed_providers"] is False
    with pytest.raises(HTTPException) as refused:
        clause.validate("barn", ALL_IN)
    assert refused.value.status_code == 422


@pytest.mark.parametrize("amount", [10**309, -10**309], ids=["huge", "huge-negative"])
def test_a_limit_too_big_for_a_float_is_refused_not_an_error(amount):
    """A whole number past a float's range is refused as any out-of-range limit is (422), never left to raise."""
    with pytest.raises(HTTPException) as refused:
        clause.validate("barn", {**VALID, "default_approval_limit": amount})
    assert refused.value.status_code == 422


@pytest.mark.parametrize("missing", [f for f in clause.FIELDS if f != "exclude_listed_providers"])
def test_every_blank_must_be_filled_in(missing):
    clause.validate("barn", VALID)
    with pytest.raises(HTTPException) as refused:
        clause.validate("barn", {k: v for k, v in VALID.items() if k != missing})
    assert refused.value.status_code == 422 and missing in refused.value.detail


def test_a_trainers_version_cant_name_a_barns_roles():
    trainers = {k: v for k, v in VALID.items() if k != "default_approvers"}
    assert clause.validate("trainer", trainers)["default_approvers"] == ["trainer"]
    with pytest.raises(HTTPException) as refused:
        clause.validate("trainer", {**trainers, "default_approvers": ["owner"]})
    assert refused.value.status_code == 422


def test_the_hash_names_the_exact_words():
    first = clause.sha256(*_render("barn", ALL_IN))
    assert first == clause.sha256(*_render("barn", dict(ALL_IN)))
    assert first != clause.sha256(*_render("barn", {**ALL_IN, "reimbursement_days": 31}))
    assert first != clause.sha256(*_render("trainer", {k: v for k, v in ALL_IN.items() if k != "default_approvers"}))


def test_with_the_vet_lists_on_not_listed_as_excluded_may_be_chosen(monkeypatch):
    """#1588: once owners can list approved and excluded vets (CARE_EMERGENCY_VET_LISTS_ENABLED on), paragraph 3's
    blank is a choice like the others: true is taken and its words are in the clause, false and left out store false.
    The words were always in the approved template, so TEMPLATE_VERSION does not change; the hash follows the words."""
    monkeypatch.setenv(vet_lists.ENV, "1")
    chosen = clause.validate("barn", ALL_IN)
    assert chosen["exclude_listed_providers"] is True
    assert clause.render("barn", chosen)[1][2].endswith("licensed veterinarian not listed as excluded.")
    assert clause.validate("barn", VALID)["exclude_listed_providers"] is False
    without = {k: v for k, v in ALL_IN.items() if k != "exclude_listed_providers"}
    assert clause.validate("barn", without)["exclude_listed_providers"] is False
    trainers = {k: v for k, v in ALL_IN.items() if k != "default_approvers"}
    assert clause.validate("trainer", trainers)["exclude_listed_providers"] is True
    with pytest.raises(HTTPException) as refused:
        clause.validate("barn", {**ALL_IN, "exclude_listed_providers": "yes"})
    assert refused.value.status_code == 422
    assert clause.TEMPLATE_VERSION == "2026-12-20"
