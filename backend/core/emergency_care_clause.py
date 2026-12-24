"""The emergency veterinary care clause for boarding and training agreements (#1597): the approved text, its blanks,
and the filled-in version a barn or a trainer offers its clients.

Approved 17 Dec 2026. Each barn and each trainer fills in the blanks to make its own version; its clients (a horse's
owner, or a minor owner's guardian) then approve that exact version. In a trainer's version "Barn" reads "Trainer",
and the two places that name a barn's roles name the trainer instead.

The blanks:
- paragraph 1: the default Approval Limit, in dollars, and who may approve when the owner has recorded nothing (a
  barn chooses among its owner, manager and trainers; a trainer's version names the trainer);
- paragraphs 2 and 3: whether an alternate contact is named;
- paragraph 3: whether a vet the owner has listed as excluded is never called. The approved table says this applies
  once the lists of approved and excluded vets (#1588) exist: it is offered while CARE_EMERGENCY_VET_LISTS_ENABLED is on
  (core/emergency_vet_lists), and left out it is stored as false. With the switch off it isn't offered and `validate`
  refuses it; a version already stored with it stands, since the switch gates choosing it, not a clause in force;
- paragraph 4: whether the humane-euthanasia paragraph is included;
- paragraph 5: the reimbursement period, in days;
- paragraph 7: whether the gross-negligence and willful-misconduct exception is included;
- paragraph 8: whether the paragraph 1 default applies until a new owner records Instructions;
- paragraph 9: whether a printed copy counts.
Paragraph 10 has no blank: where a barn and a trainer both have a version for a horse, the owner chooses for the
horse in EquineSync (its emergency veterinary authorization) which applies, and otherwise the trainer's does. Until
2026-12-20 the owner named it in the Instructions' free text, which nothing read for staff in an emergency.

`render` turns a party and its blanks into the clause's paragraphs. The text's hash is what a client's approval names,
so an approval counts only for the exact words approved.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, List, Tuple

from fastapi import HTTPException

from core.emergency_vet_lists import enabled as vet_lists_enabled

TEMPLATE_VERSION = "2026-12-20"     # 2026-12-20: paragraph 10's choice is made for the horse in EquineSync
                                    # 2026-12-18: paragraph 10, which version applies where both have one
TITLE = "Emergency Veterinary Care; Pre-Authorization"
BARN = "barn"
TRAINER = "trainer"
PARTIES = (BARN, TRAINER)
APPROVER_ROLES = ("owner", "manager", "trainers")      # a barn's roles, in the order the clause names them
MAX_APPROVAL_LIMIT = 1_000_000
MAX_REIMBURSEMENT_DAYS = 365
FLAGS = ("alternate_contact", "exclude_listed_providers", "include_euthanasia", "gross_negligence_exception",
         "default_after_sale", "printed_copy")
FIELDS = ("default_approval_limit", "default_approvers", "reimbursement_days") + FLAGS


def _money(amount: float) -> str:
    whole = float(amount).is_integer()
    return f"${amount:,.0f}" if whole else f"${amount:,.2f}"


def _either(words: List[str]) -> str:
    """'owner', 'owner or manager', 'owner, manager or trainers'."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


def validate(party: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The blanks as a party may fill them in: every blank present, of its own type, nothing else."""
    if party not in PARTIES:
        raise HTTPException(422, "Unknown clause party")
    if not isinstance(body, dict):
        raise HTTPException(422, "Fill in the clause's blanks")
    extra = sorted(set(body) - set(FIELDS))
    if extra:
        raise HTTPException(422, f"Unknown blank: {extra[0]}")
    if not vet_lists_enabled():
        if body.get("exclude_listed_providers") is True:
            raise HTTPException(422, "\"Not listed as excluded\" applies once owners can list approved and excluded vets")
        body = {**body, "exclude_listed_providers": False}
    elif "exclude_listed_providers" not in body:       # a page from before the choice was offered leaves it out
        body = {**body, "exclude_listed_providers": False}
    missing = [f for f in FIELDS if f not in body and not (f == "default_approvers" and party == TRAINER)]
    if missing:
        raise HTTPException(422, f"Fill in every blank (missing: {missing[0]})")
    amount = body["default_approval_limit"]
    # A whole number is never infinite, and one past a float's range would raise in isfinite: the range check refuses it.
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or (isinstance(amount, float)
                                                                            and not math.isfinite(amount)):
        raise HTTPException(422, "default_approval_limit must be a number")
    if amount <= 0 or amount > MAX_APPROVAL_LIMIT or round(amount, 2) != amount:
        raise HTTPException(422, f"default_approval_limit must be more than $0 and at most {_money(MAX_APPROVAL_LIMIT)}, in cents at most")
    days = body["reimbursement_days"]
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_REIMBURSEMENT_DAYS:
        raise HTTPException(422, f"reimbursement_days must be a whole number of days from 1 to {MAX_REIMBURSEMENT_DAYS}")
    for flag in FLAGS:
        if not isinstance(body[flag], bool):
            raise HTTPException(422, f"{flag} must be true or false")
    clean: Dict[str, Any] = {"default_approval_limit": float(amount) if not float(amount).is_integer() else int(amount),
                             "reimbursement_days": days, **{flag: body[flag] for flag in FLAGS}}
    if party == BARN:
        roles = body["default_approvers"]
        if not isinstance(roles, list) or not roles or any(r not in APPROVER_ROLES for r in roles) or len(set(roles)) != len(roles):
            raise HTTPException(422, "default_approvers names one or more of: owner, manager, trainers")
        clean["default_approvers"] = [r for r in APPROVER_ROLES if r in roles]
    elif body.get("default_approvers") not in (None, ["trainer"]):
        raise HTTPException(422, "A trainer's version names the trainer as the one who may approve")
    else:
        clean["default_approvers"] = ["trainer"]
    return clean


def render(party: str, blanks: Dict[str, Any]) -> Tuple[str, List[str]]:
    """The clause's title and its numbered paragraphs, for `party`, with `blanks` (as `validate` returns them)."""
    b = blanks
    p = "Barn" if party == BARN else "Trainer"
    if party == BARN:
        who_may = "which of Barn's owner, manager and trainers may give that approval; "
        default_who = f"only Barn's {_either(list(b['default_approvers']))} may approve"
        staff = "Barn and its staff are"
        holds = "it holds"
    else:
        who_may = ""
        default_who = "only Trainer may approve"
        staff = "Trainer and Trainer's staff are"
        holds = "Trainer holds"
    alternate_and = " and Owner's alternate contact" if b["alternate_contact"] else ""
    alternate_or = " or the alternate contact" if b["alternate_contact"] else ""
    unreachable = "Owner and the alternate contact cannot" if b["alternate_contact"] else "Owner cannot"
    paragraphs = [
        "1. Owner's instructions. Owner shall record, and keep current, Owner's instructions for emergency veterinary "
        "care for each Horse in the Authorization Record in EquineSync (the \"Instructions\"). The Instructions may "
        f"include: the dollar amount up to which {p} may approve emergency treatment without first reaching Owner (the "
        f"\"Approval Limit\"); {who_may}Owner's preferred veterinarian; any approved or excluded veterinary providers; "
        "and any treatments that require Owner's consent. If Owner records no Instructions, the Approval Limit is "
        f"{_money(b['default_approval_limit'])} and {default_who}.",
        f"2. Reaching Owner first. If a Horse needs emergency veterinary care, {p} will make reasonable efforts to "
        f"contact Owner{alternate_and} before approving treatment.",
        f"3. When Owner cannot be reached. If {p} cannot reach Owner{alternate_or} in time to protect the Horse's life "
        "or welfare, Owner authorizes the persons named in the Instructions to call a veterinarian and approve the "
        "emergency care the attending veterinarian considers necessary, up to the Approval Limit and subject to the "
        f"Instructions. If Owner's preferred veterinarian is unavailable, {p} may call another available licensed "
        f"veterinarian{' not listed as excluded' if b['exclude_listed_providers'] else ''}.",
        f"4. Limits. {p} will not approve care above the Approval Limit, surgery, referral to an equine hospital, or "
        "euthanasia without Owner's consent, except as the Instructions allow."
        + (f" {p} may approve humane euthanasia only if the attending veterinarian determines in writing that it is "
           f"necessary to end severe suffering, {unreachable} be reached after reasonable efforts, and the "
           "Instructions permit it." if b["include_euthanasia"] else ""),
        "5. Costs. Owner is responsible for all veterinary, transport and related costs of care given under this "
        f"Section and shall reimburse {p} for any such costs {p} pays within {b['reimbursement_days']} "
        f"day{'' if b['reimbursement_days'] == 1 else 's'} of invoice.",
        "6. Insurance. Owner shall record in the Instructions any mortality or major-medical insurance on the Horse and "
        f"the insurer's emergency contact. {p} will make reasonable efforts to notify the insurer when asked, but Owner "
        "remains responsible for meeting the policy's requirements.",
        f"7. Good-faith decisions. {staff} not liable for decisions made in good faith under this Section and the "
        f"Instructions{', except for gross negligence or willful misconduct' if b['gross_negligence_exception'] else ''}.",
        "8. Change of ownership. The Instructions end when the Horse is sold or otherwise changes owner. The new owner "
        f"must record new Instructions; until then, {p} will treat the Horse as having none"
        f"{' and apply the default in paragraph 1' if b['default_after_sale'] else ''}.",
        "9. EquineSync. The parties acknowledge that EquineSync only stores and displays the Instructions, does not "
        "provide veterinary care, contact a veterinarian or authorize treatment, and is not a party to this Agreement. "
        f"If EquineSync is unavailable, {p} will act on the most recent Instructions {holds}"
        f"{', including a printed copy,' if b['printed_copy'] else ''} and this Section.",
        # Paragraph 10 (#1597): a horse a barn and a trainer both care for. The owner chooses for the horse which
        # version applies (core/safeguarding: the horse's emergency veterinary authorization, clause_applies, which
        # staff read on the incident); where they choose neither, the trainer's, since the trainer makes the care
        # decisions and the barn carries them out.
        ("10. Barn and trainer. If Owner has also approved a trainer's version of this Section for a Horse, the version "
         "Owner chooses for that Horse in EquineSync applies to it. If Owner chooses neither, the trainer's version "
         "applies, and Barn will carry out the emergency care decisions the trainer makes under it.") if party == BARN else
        ("10. Trainer and barn. If Owner has also approved a barn's version of this Section for a Horse, the version "
         "Owner chooses for that Horse in EquineSync applies to it. If Owner chooses neither, this version applies."),
    ]
    return TITLE, paragraphs


def text_of(title: str, paragraphs: List[str]) -> str:
    return "\n\n".join([title, *paragraphs])


def sha256(title: str, paragraphs: List[str]) -> str:
    return hashlib.sha256(text_of(title, paragraphs).encode("utf-8")).hexdigest()
