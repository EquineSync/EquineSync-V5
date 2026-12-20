"""Payment before access for a self-serve horse owner, and for the roles ``PAYWALL_GATE_ROLES`` names.

Founder, 10 Nov 2026: "we need to collect payment info before access is granted". A horse owner who signed up on
the public sign-up page onto a paid owner plan, in their own private workspace, reaches the product only once that
workspace has an active, trialing or past-due subscription on a paid plan. Stripe Checkout's 14-day trial collects
the card, so a trialing subscription counts. Until then the routers mounted behind the facility gate (core.tenancy,
PRODUCT_FACILITY_DEPS) and barn creation (by route and by editor command) answer 402 ``payment_required``, and the app
sends them to billing. Routers mounted without that gate (horses, tasks, dashboard, pulse, horse moves, owner intake,
the owner's provider and trainer bills) take the payment gate alone (core.tenancy.make_require_paid_owner_optional_auth;
lead, 12 Nov 2026); sharing a horse stays open there.

Lead's rulings, 10 Nov 2026 (from the founder's words):
- the horse-owner dunning carve-out (core.tenancy) is for paying customers who fall behind, not accounts that never
  paid;
- "free" (the Invited Client plan) is never a self-serve choice; it is for owners a barn invites, so a "free"
  subscription does not count as paid here.

Paid status is read from the workspace's subscriptions only, never the user row: sign-up leaves the user row at
"pending_payment" and nothing moves it, and the legacy /membership/start-trial (retired, 410) set it to "trialing"
with no card.

A workspace with a paid plan in force now (active, trialing or past due) is let in. Once that ends, it is let in only
if money was actually collected for it at some point (or EquineSync comped it with no end; a free period counts
only until its end, core/free_periods.py): it then falls through to the dunning
rules in core.tenancy, where a horse owner keeps their data, since the carve-out is for paying customers who fall
behind. A trial that ended without a charge (cancelled in the trial, or the card failed at its end) is refused again.

Never gated: platform roles (with or without a privileged session), barn staff, invited owners, an owner whose barn
is no longer their own workspace, parents and guardians, limited trials, riders, providers, and legacy accounts with
no sign-up source. Trainers and facility owners are not gated either, unless ``PAYWALL_GATE_ROLES`` names them (below).

Barn owners and trainers (founder's 21m: "21m start at 78", 15 Nov 2026). Promotion 78 ends the sign-up review for
barns and trainers, so a public sign-up in those roles would reach the product with no card. ``PAYWALL_GATE_ROLES``
(a comma-separated list; today ``barn_owner`` and ``trainer`` mean something) puts a role under this same gate, on
the plans of its own family (``ROLE_PLANS``): the sign-up records one of them, never a free one, and the account
reaches the product once a paid plan is in force on its own workspace. A barn owner buys the barn plan there before
the barn exists (core/barn_plan.py moves it to the barn they then create), so an unpaid one may not create it. While
the gate covers an account, checkout sells it only a plan of its own family: a barn owner holds the barn's management
permission, which would otherwise let them start a cheaper plan of another family and count as paid (independent
review, 15 Nov 2026).

A barn made by sign-up, once it exists (lead's rulings, 15 Nov 2026: "payment before access" cannot end in free use
for good). A barn with no plan in force is restricted by nothing else: the facility gate (core.tenancy) stops only a
disabled barn and one in dunning, which is a plan past due, and plan limits only warn. So a barn owner could start
the trial, create the barn and cancel before the first charge. One rule, read from the BARN, while
``PAYWALL_GATE_ROLES`` names ``barn_owner``: a barn its creator made by self-serve sign-up, as a barn owner or as a
horse owner, needs a barn plan in force, or one that was once paid for, or a comp (``workspace_has_paid`` for the
barn). While it has none, anyone with a management role in it gets the same 402, its creator included while they
manage it: handing the barn to a second manager opens nothing. A creator who is demoted is staff there like any
other (lead, 15 Nov 2026: refusing them whatever their role meant letting staff buy a barn its plan, which changed
where webhooks file plans even with the setting empty). A barn that once paid falls
through to the dunning rules, as an owner's workspace does. A barn plan still in force on the creator's own account
also counts: one the move to the barn left behind (core/barn_plan.py says why, and support is told) is being paid
for, and nobody is refused over where it is filed. The barn's staff and members are not read (founder,
15 Nov 2026, 21m-members: "managers only"). A barn a trainer created is not covered (the trainer-fee questions are open),
and while the rule is on a trainer cannot create one (below). Everyone the rule refuses is the barn's management, so
each of them can buy the barn its plan as management always could.

A horse owner and a barn (lead's ruling, 15 Nov 2026). A horse owner may create a barn too (core.barn_joining
CREATOR_ROLES), on the owner plan, which is not a barn's and never moves to it: a barn for the price of an owner
plan, or for nothing once its trial is cancelled. And creating a barn moves a person's home to it for good: nothing
returns them to their own workspace, where the owner plan they pay for is. The same is true of a trainer and the
trainer plan. So, while the setting names ``barn_owner``, neither a horse owner nor a trainer can create a barn (``barn_creation_refusal``: the route and the editor command
answer 403, and the barn page does not offer it and says why). A barn a horse owner made BEFORE that is read by the barn rule like
a barn owner's (lead's ruling on the production count of 15 Nov 2026, which found no such account it would refuse):
a barn made by sign-up needs a barn plan.

Empty, the setting changes nothing. Set, it covers every account that fits, old or new: a public sign-up from before
the setting that was recorded on a plan of its family and has never paid is asked to pay at its next request; one
recorded on "free" is not covered. The barn rule has no plan to read: it covers every barn made by self-serve sign-up
as a barn owner or a horse owner that has never paid and has no comp, whenever the barn was made. The setting is read as a person would type it (commas, semicolons, spaces or new
lines between names; quotes and a hyphen for the underscore forgiven). A name with no plans here (a typing mistake,
a role not built yet) covers nobody, so what the gate covers is reported, with any name it did not recognise, on
the keyless readiness probe (``snapshot``; GET /api/health/ready, ``payment_before_access``).

Emergency off switch: ``PAYWALL_GATE_DISABLED=1`` stops every refusal this gate makes (no 402, /auth/me reports
``payment_required: false``, a "free" sign-up and checkout are allowed again), so a wrong refusal never needs a code
change to undo. It does not bring back the app's old redirect of a ``pending_payment`` user row to billing: that row is
never updated after checkout, so the redirect sent paying owners to billing at every sign-in, and it stays removed.
"""
from __future__ import annotations

import asyncio
import os
import re
from contextvars import ContextVar
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple

from core import free_periods
from core.billing_provisioning import PLAN_CATALOG
from core.billing_workspace import personal_workspace_id
from core.limited_trial import is_limited_trial_account, is_limited_trial_path
from core.permissions import PLATFORM_ROLES, platform_role
from core.entitlements import normalize_subscription_status
from core.store_subscriptions import is_active

DISABLE_ENV = "PAYWALL_GATE_DISABLED"
ROLES_ENV = "PAYWALL_GATE_ROLES"
STATUS_CODE = 402
# No promise of a free trial here: an account that has had a subscription before gets none (trial_days_for), and
# these words reach every refused request. The pay button says what its own Checkout carries.
DETAIL = {"code": "payment_required", "message": "Add a payment method to start using EquineSync."}
# Slice 1b (decision 2, 15 Dec 2026): a workspace this gate would refuse, whose last plan was a free period that ended
# unpaid, is read-only until it pays, not locked (``refusal``). Behind FINANCE_FEATURES=free_period. Its writes are
# refused 403 with these words, a string as the dunning read-only refusal is, so a screen's toast shows them; the code
# rides in its own header (exposed to the app's origin in server.py's CORS settings).
FREE_PERIOD_READ_ONLY = "free_period_read_only"
FREE_PERIOD_READ_ONLY_STATUS = 403
FREE_PERIOD_READ_ONLY_DETAIL = "Your free period has ended. This workspace is read-only until you choose a plan."
REFUSAL_CODE_HEADER = "X-Refusal-Code"
PAYMENT_REQUIRED = "payment_required"
# What the free-period admin answer says of a workspace this gate does not cover (lead, 15 Dec 2026).
NOT_COVERED_NOTE = "Not covered by the payment gate: nothing changes when this free period ends."

# The paid self-serve owner plans this gate covers: the plan every public horse-owner sign-up now records (the one it
# names, or DEFAULT_OWNER_PLAN when it names none; naming "free" is refused). An account recorded on "free" is not
# gated: older accounts and limited trials. A self-serve owner who picks "free" at the plan step keeps their paid plan
# on the user row, and a "free" subscription never counts as paid, so they stay gated.
GATED_PLANS = frozenset({"individual_owner", "private_owner_plus"})
DEFAULT_OWNER_PLAN = "individual_owner"   # the sign-up page's recommended owner plan (Signup.jsx ROLE_TO_PLAN)
OWNER_ROLE = "horse_owner"
# Each role this gate can cover, with the paid plans of its own family: the only plans its public sign-up may record,
# and the only ones it is gated on. Horse owners are always covered; another role only while PAYWALL_GATE_ROLES names
# it. The default is the sign-up page's recommended plan for the role (Signup.jsx ROLE_TO_PLAN).
ROLE_PLANS: Dict[str, FrozenSet[str]] = {
    OWNER_ROLE: GATED_PLANS,
    "barn_owner": frozenset({"starter_barn", "advanced_barn", "elite_barn"}),
    "trainer": frozenset({"trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"}),
}
DEFAULT_PLANS = {OWNER_ROLE: DEFAULT_OWNER_PLAN, "barn_owner": "starter_barn", "trainer": "trainer_no_lesson"}
# A plan with no price and no Stripe product (as routes/subscriptions.py's LOCAL_FREE_TIERS reads the catalog).
FREE_PLANS = frozenset(
    tier["tier_code"] for tier in PLAN_CATALOG
    if not tier.get("stripe_provisioned") and not tier.get("contact_sales")
    and (tier.get("monthly_price_cents") or 0) == 0)
# Evidence that money was collected and kept: Stripe's subscription payments (db.payments, written on invoice.paid and
# invoice_payment.paid since August, with each refund and dispute written back onto the payment), and the ledger's
# "paid" facts (core/subscription_payment_ledger.py, since 27 Oct 2026: an invoice with money taken, a store purchase
# or renewal outside a trial).
LEDGER_COLLECTION = "subscription_payment_ledger"
LEDGER_PAID = "paid"
LEDGER_REFUNDED = "refunded"
# Lead's ruling, 10 Nov 2026: "paid once" means at least one payment whose money was kept, judged per payment. A
# payment fully refunded, or under a lost or still-open dispute, does not count; a partial refund, a won dispute and a
# closed inquiry do. One refunded month never cancels another payment that was kept.
DISPUTE_NOT_KEPT = frozenset({"lost", "needs_response", "under_review", "warning_needs_response",
                              "warning_under_review", "charge_refunded"})
_SCAN = 500   # payments or ledger facts read per workspace; a self-serve owner has a few dozen at most
# Slice 1b: the rows _in_force_status reads while ``refusal`` is deciding, so the last-plan check reuses them instead of
# reading the barn and its plan again (third independent review). Opened and closed by ``refusal`` itself, and only
# with FINANCE_FEATURES=free_period on: outside it, and with the switch off, nothing is kept.
_SEEN: ContextVar = ContextVar("paywall_gate_seen", default=None)
COMP_PROVIDER = "comped"   # core.comped_plans.PROVIDER (not imported: that module reaches core.tenancy)
BARN_SOURCE = "self_serve_signup"   # core.barn_plan.BARN_SOURCE: a barn its creator made by sign-up
# The barn rule is on while the setting names this role, and it asks for a plan of this role's family.
BARN_RULE_ROLE = "barn_owner"
# The roles a person may have created their barn as (users.created_barn_as_role) for the barn rule to cover the barn.
# core.barn_joining.CREATOR_ROLES also has trainer: excepted until the founder answers the trainer-fee questions. A
# horse owner can no longer create one while the rule is on (``barn_creation_refusal``); one they made before is read.
BARN_CREATOR_ROLES = frozenset({"barn_owner", "horse_owner"})
# While the gate covers barn owners a horse owner cannot create a barn. One code for the app; the words are the
# lead's. Not "sign up as a barn owner": one address is one account, so that would send them nowhere.
HORSE_OWNER_BARN_DETAIL = {
    "code": "horse_owner_cannot_create_barn",
    "message": "A horse owner account can't create a barn. To run a barn too, contact support@equine-sync.com.",
}
# The same for a trainer, until the founder answers the trainer-fee questions (lead, 15 Nov 2026): the trainer plan
# is the trainer's and never moves to a barn, and creating a barn moves their home to it for good.
TRAINER_BARN_DETAIL = {
    "code": "trainer_cannot_create_barn",
    "message": "A trainer account can't create a barn. To run a barn too, contact support@equine-sync.com.",
}
_CANNOT_CREATE_A_BARN = {OWNER_ROLE: HORSE_OWNER_BARN_DETAIL, "trainer": TRAINER_BARN_DETAIL}
_BARN_MANAGEMENT = frozenset({"admin", "barn_manager", "barn_owner"})   # core.barn_scope.BARN_MANAGEMENT_ROLES
SIGNUP_DETAIL = {"code": "plan_required",
                 "message": "Choose an owner plan to create your account. The free plan is for owners a barn invites."}
# The same refusal for the other roles: one code for the app, and the kind of plan to choose. No promise of a trial.
_SIGNUP_DETAILS = {
    "barn_owner": {"code": "plan_required", "message": "Choose a barn plan to create your account."},
    "trainer": {"code": "plan_required", "message": "Choose a trainer plan to create your account."},
}
# Checkout's refusal of a plan outside the account's family, while the gate covers the account. The account exists
# by then, so these words do not say "to create your account".
_PLAN_KINDS = {OWNER_ROLE: "an owner plan", "barn_owner": "a barn plan", "trainer": "a trainer plan"}
# Stripe keeps a subscription past_due for weeks after a failed charge, the trial's first charge included, so past_due
# counts as paid only for a workspace that was once charged.


def disabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = ((env if env is not None else os.environ).get(DISABLE_ENV) or "").strip().lower()
    return value in ("1", "true", "yes", "on")


def _role(role: Optional[str]) -> str:
    return (role or "").strip().lower()


def _named(env: Optional[Mapping[str, str]] = None) -> List[str]:
    """The names in PAYWALL_GATE_ROLES, read as a person would type them: commas, semicolons, spaces or new lines
    between them, quotes dropped, a hyphen taken for the underscore."""
    raw = (env if env is not None else os.environ).get(ROLES_ENV) or ""
    return [name for name in (_role(part).replace("-", "_") for part in re.split(r"[,;\s\"']+", raw)) if name]


def switched_roles(env: Optional[Mapping[str, str]] = None) -> FrozenSet[str]:
    """The roles PAYWALL_GATE_ROLES puts under the gate beside horse owners. Only a role with plans here counts."""
    return frozenset(name for name in _named(env) if name in ROLE_PLANS and name != OWNER_ROLE)


# What the keyless readiness probe may show of a name the gate has no plans for: only a token shaped like a role
# name, and only so many of them. The probe needs no sign-in, so a secret pasted into the wrong setting must never be
# read back (the lead's independent review of #1533, 16 Nov 2026).
_ROLE_NAME_SHAPE = re.compile(r"^[a-z][a-z_]{0,39}$")
UNRECOGNISED_SHOWN = 10


def snapshot(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """What the gate covers now, for the keyless readiness probe; no secret. A mistyped role name covers nobody and
    nothing else says so: ``unrecognised`` lists the names in the setting that have no plans here, so whoever set it
    can read back from the running service that it took. Only names shaped like a role name are listed, ten at
    most; ``unrecognised_not_shown`` counts the rest, so a value that is not a role name is counted, never shown."""
    off = disabled(env)
    unknown = sorted({name for name in _named(env) if name not in ROLE_PLANS})
    shown = [name for name in unknown if _ROLE_NAME_SHAPE.match(name)][:UNRECOGNISED_SHOWN]
    return {"off": off, "roles": [] if off else sorted({OWNER_ROLE} | switched_roles(env)),
            "unrecognised": shown, "unrecognised_not_shown": len(unknown) - len(shown)}


def gated_plans_for(role: Optional[str]) -> FrozenSet[str]:
    """The plans this role is gated on now: its own family's when the gate covers the role, else none."""
    name = _role(role)
    if disabled() or not (name == OWNER_ROLE or name in switched_roles()):
        return frozenset()
    return ROLE_PLANS.get(name, frozenset())


def signup_detail(role: Optional[str]) -> Dict[str, str]:
    """The plan_required refusal in the words for this role's plans."""
    return dict(_SIGNUP_DETAILS.get(_role(role), SIGNUP_DETAIL))


# Checkout's refusal of a plan that is not a barn's, to a manager the barn rule refuses (``barn_checkout_refuses_tier``).
# "keep using": their barn exists and they have been using it. "start using" (``checkout_detail``) is for an account
# that has no barn yet (lead's words, 16 Nov 2026).
BARN_CHECKOUT_DETAIL = {"code": "plan_required", "message": "Choose a barn plan to keep using EquineSync."}


def checkout_detail(role: Optional[str]) -> Dict[str, str]:
    """Checkout's refusal of a plan outside the family of an account the gate covers."""
    return {"code": "plan_required",
            "message": f"Choose {_PLAN_KINDS.get(_role(role), 'a plan of your own')} to start using EquineSync."}


def checkout_refuses_tier(user: Optional[Dict[str, Any]], tier: Optional[str]) -> bool:
    """An account the gate covers asking Checkout for a paid plan outside its own family. Such a plan would count as
    paid (``workspace_has_paid`` asks only for a paid plan in force), and the role table lets a barn owner start any
    of them. Pure, like ``applies_to``."""
    return applies_to(user) and (tier or "").strip().lower() not in gated_plans_for((user or {}).get("role"))


async def barn_checkout_refuses_tier(db, user: Optional[Dict[str, Any]], tier: Optional[str]) -> bool:
    """A manager the barn rule refuses asking Checkout for a plan that is not a barn's. The role table sells a
    manager an owner's, a trainer's or a provider's plan, which is filed on their own account: they would be charged
    and the barn would still be refused (independent review, 15 Nov 2026). A barn plan is never refused here and
    costs no read; anything else is read as the rule reads it, so nothing changes while the rule is off or the barn
    has paid."""
    if (tier or "").strip().lower() in ROLE_PLANS[BARN_RULE_ROLE]:
        return False
    return await barn_payment_required(db, user)


# The sign-ups the gate reads as self-serve: a public sign-up, and an account a platform administrator set up with a free
# period (free-period slice 2; the lead on #1928, 7648678475, open point 1), read exactly as a sign-up is, no wider.
SIGN_UP_SOURCES = frozenset({"marketplace", "admin_setup"})


def applies_to(user: Optional[Dict[str, Any]]) -> bool:
    """Whether this account is a self-serve sign-up in a role the gate covers, on a paid plan of that role's family,
    in their own workspace. Pure: no reads."""
    if not user:
        return False
    plans = gated_plans_for(user.get("role"))
    if not plans:
        return False
    if user.get("signup_source") not in SIGN_UP_SOURCES or user.get("workspace") != "private":
        return False
    if not user.get("id") or user.get("barn_id") != personal_workspace_id(user):
        return False
    plan = (user.get("subscription_plan_code") or user.get("membership_tier") or "").strip().lower()
    if plan not in plans or is_limited_trial_account(user):
        return False
    return _not_platform_staff(user)


def _not_platform_staff(user: Dict[str, Any]) -> bool:
    """The one exemption both rules share. Platform staff are never gated, with or without a privileged session:
    without one, the route's own refusal (no_session, step_up_required) must reach the app, not a 402 that sends an
    operator to billing."""
    return platform_role(user) not in PLATFORM_ROLES


def refuses_signup_tier(role: Optional[str], tier: Optional[str], enrollment_path: Optional[str]) -> bool:
    """A public sign-up, in a role the gate covers, naming any plan but one of that role's own: "free" (ruling (b)), or
    another role's or a legacy tier, which this gate would not cover. A limited trial keeps its own plan."""
    plans = gated_plans_for(role)
    if not plans or (tier or "").strip().lower() in plans:
        return False
    return not is_limited_trial_path(enrollment_path, _role(role))


def default_signup_tier(role: Optional[str], enrollment_path: Optional[str]) -> str:
    """The plan recorded for a public sign-up that names none. Lead's ruling, 10 Nov 2026: only an invitation (an
    invited owner, or an account a trainer or barn makes, none of which come through /auth/signup) lands on the $0
    plan, so a self-serve horse owner who names no plan is put on the owner plan and gated until they pay. A limited
    trial keeps "free", and with the gate off this is the server's old default. The same for each role the gate
    covers, with that role's default plan."""
    name = _role(role)
    if not gated_plans_for(name) or is_limited_trial_path(enrollment_path, name):
        return "free"
    return DEFAULT_PLANS[name]


async def _in_force_status(db, workspace_id: str) -> Optional[str]:
    """The status of the workspace's subscription when it is in force on a paid plan, else None. A free period
    (core/free_periods.py) is in force until its end and not at it."""
    seen = _SEEN.get()
    barn = await db.barns.find_one({"id": workspace_id}, {"_id": 0, "subscription_id": 1} if seen is None else
                                   {"_id": 0, "subscription_id": 1, "last_inactive_subscription_id": 1})
    sub_id = (barn or {}).get("subscription_id")
    if seen is not None:
        seen[workspace_id] = {"barn": barn or {}, "row": None}
    if not sub_id:
        return None
    fields = {"_id": 0, "id": 1, "status": 1, "plan_tier_code": 1, free_periods.FIELD: 1}
    sub = await db.subscriptions.find_one({"id": sub_id}, fields if seen is None else {**fields, "barn_id": 1})
    if seen is not None:
        seen[workspace_id]["row"] = sub
    if not is_active(sub) or (sub.get("plan_tier_code") or "").strip().lower() in FREE_PLANS:
        return None
    if not free_periods.in_force(sub, free_periods.now()):
        return None
    return normalize_subscription_status(sub.get("status"))   # a missing status reads "active", as is_active reads it


def _kept(payment: Mapping[str, Any]) -> bool:
    """A Stripe subscription payment whose money EquineSync kept. The refund totals are Stripe's own
    (charge.refunded) and the admin refund path's; the dispute status is the latest charge.dispute.* one."""
    amount = int(payment.get("amount_cents") or 0)
    refunded = max(int(payment.get("stripe_amount_refunded_cents") or 0), int(payment.get("refunded_amount_cents") or 0))
    if amount <= 0 or refunded >= amount:
        return False
    return (payment.get("stripe_dispute_status") or "").strip().lower() not in DISPUTE_NOT_KEPT


async def _ever_paid(db, workspace_id: str) -> bool:
    # Stripe, per payment: db.payments carries each charge with its refund total and dispute status.
    payments = await db.payments.find(
        {"barn_id": workspace_id, "status": {"$in": ["succeeded", "refunded"]}, "amount_cents": {"$gt": 0},
         "subscription_id": {"$nin": [None, ""]}},
        {"_id": 0, "amount_cents": 1, "stripe_amount_refunded_cents": 1, "refunded_amount_cents": 1,
         "stripe_dispute_status": 1, "stripe_invoice_id": 1}).to_list(length=_SCAN)
    if any(_kept(p) for p in payments):
        return True
    judged_invoices = {p["stripe_invoice_id"] for p in payments if p.get("stripe_invoice_id")}
    facts = await getattr(db, LEDGER_COLLECTION).find(
        {"account_id": workspace_id, "kind": {"$in": [LEDGER_PAID, LEDGER_REFUNDED]}},
        {"_id": 0, "source": 1, "kind": 1, "refs": 1}).to_list(length=_SCAN)
    # A Stripe paid fact whose invoice has no payment row to judge (no payment intent recorded) counts, as on main.
    if any(f.get("source") == "stripe" and f.get("kind") == LEDGER_PAID
           and (f.get("refs") or {}).get("stripe_invoice_id") not in judged_invoices for f in facts):
        return True
    # Store facts name no transaction; each store refund takes back one whole purchase, so some money was kept only
    # while purchases outnumber refunds.
    store_paid = sum(1 for f in facts if f.get("source") == "store" and f.get("kind") == LEDGER_PAID)
    store_refunded = sum(1 for f in facts if f.get("source") == "store" and f.get("kind") == LEDGER_REFUNDED)
    if store_paid > store_refunded:
        return True
    # A comp counts, in force or ended, as it always has. A free period (a comp with an end) counts only if what an
    # account is after one says so (core/free_periods.after_end: "never paid", so it does not): money is never
    # collected for one, and in force it is read above, from the pointer. A free period given on the record of an
    # open-ended comp that had ended keeps what that comp counted for, on the account it was given on only
    # (free_periods.open_ended_comp_counts).
    comps = await db.subscriptions.find(
        {"barn_id": workspace_id, "billing_provider": COMP_PROVIDER, "plan_tier_code": {"$nin": sorted(FREE_PLANS)}},
        {"_id": 0, "barn_id": 1, free_periods.FIELD: 1, free_periods.OPEN_ENDED_COMP: 1}).to_list(length=_SCAN)
    return any(not free_periods.is_free_period(row) or free_periods.open_ended_comp_counts(row)
               or free_periods.after_end(row) != free_periods.NEVER_PAID for row in comps)


async def workspace_has_paid(db, workspace_id: str) -> bool:
    """A workspace (a barn) has a paid plan in force, or money was once collected for one. A subscription in force with
    no plan recorded counts as paid, so a paying customer is never refused over a missing field."""
    status = await _in_force_status(db, workspace_id)
    if status and status != "past_due":
        return True
    return await _ever_paid(db, workspace_id)


async def has_paid(db, user: Dict[str, Any]) -> bool:
    """``workspace_has_paid`` for the person's own workspace."""
    return await workspace_has_paid(db, personal_workspace_id(user))


def barn_creation_refusal(user: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The refusal for a horse owner or a trainer who asks to create a barn while the gate covers barn owners, else
    None. Pure. Asked before anything is written, by the route, by the editor command (so no receipt is left
    pending) and by ``core.barn_joining.create_own_barn`` itself."""
    if not user or not barn_rule_on():
        return None
    detail = _CANNOT_CREATE_A_BARN.get(_role(user.get("role")))
    if not detail or user.get("workspace") != "private":
        return None                          # another role; or already in a barn, which creation says itself
    return dict(detail)


def barn_rule_on() -> bool:
    """Whether the barn rule is in force: the gate covers barn owners."""
    return bool(gated_plans_for(BARN_RULE_ROLE))


def barn_rule_may_apply(user: Optional[Dict[str, Any]]) -> bool:
    """The pure half of the barn rule: an account it could refuse, before anything is read. Someone standing in a
    barn that is not their own account, as its management, while the gate covers barn owners. Whether THIS barn was
    made by sign-up, by whom, and whether it has paid, are read by ``barn_payment_required``."""
    if not user or not gated_plans_for(BARN_RULE_ROLE):
        return False
    # In a barn: anywhere but their own workspace. Not "workspace is barn": an account made by accepting an invite
    # has no ``workspace`` on its row (routes/invites.py), and that is how a second manager usually arrives
    # (independent review, 15 Nov 2026).
    if user.get("workspace") == "private" or not user.get("id") or not user.get("barn_id"):
        return False
    if user.get("barn_id") == personal_workspace_id(user):
        return False
    if _role(user.get("role")) not in _BARN_MANAGEMENT:
        return False                         # staff and members are not read, a demoted creator among them
    return _not_platform_staff(user)


async def barn_payment_required(db, user: Optional[Dict[str, Any]]) -> bool:
    """The barn rule: the barn this person manages was made by self-serve sign-up, as a barn owner or a horse owner
    (``BARN_CREATOR_ROLES``), and it has no paid plan in force and never paid.

    Nothing is read for an account the pure half does not fit. For one it fits (every management account in every
    barn), on every request while the setting names barn owners: the barn, and
    a barn not made by sign-up stops there, as does a creator whose own row says the barn is not covered; then what
    ``workspace_has_paid`` reads for the barn (two reads when a plan is in force and not past due, and it stops
    there; the payments, ledger and comp reads as well otherwise); then, for a barn that has not paid, its
    creator's row for a manager who is not the creator, and the creator's own account. A manager of a barn a
    trainer made pays the reads up to the creator's row on every request: no such barn can be made while the rule
    is on. The reads are ``barn_unpaid``'s, for the barn they manage."""
    if not barn_rule_may_apply(user):
        return False
    return await barn_unpaid(db, user["barn_id"], reader=user)


async def barn_unpaid(db, barn_id: Optional[str], *, reader: Dict[str, Any]) -> bool:
    """The barn rule, read from the barn: it was made by self-serve sign-up, as a barn owner or a horse owner, it has no
    paid plan in force and never paid, and no barn plan is in force on its creator's own account. While the rule is
    off (``barn_rule_on``), never. ``barn_payment_required`` asks it for the barn a manager stands in; the in-app
    assistant's route (routes/assistant_chat) asks it for anyone's barn, since a question spends the barn's day,
    which is why this half reads no role. ``reader`` is the person asking: when they are the barn's creator, their
    own row stands in for the creator's, as it always has, and saves a read."""
    if not barn_id or not barn_rule_on():
        return False
    barn = await db.barns.find_one({"id": barn_id, "source": BARN_SOURCE}, {"_id": 0, "id": 1, "created_by": 1})
    creator_id = (barn or {}).get("created_by")
    if not isinstance(creator_id, str) or not creator_id:
        return False
    is_creator = creator_id == reader.get("id")
    if is_creator and not _covered_creator(reader):
        return False                         # their own row says so: no further read (a barn a trainer made, say)
    # Asked before a manager's read of the creator's row: a barn that has paid, the usual one, stops here.
    if await workspace_has_paid(db, barn_id):
        return False
    creator = reader if is_creator else await db.users.find_one(
        {"id": creator_id}, {"_id": 0, "id": 1, "role": 1, "signup_source": 1, "created_barn_as_role": 1})
    if not _covered_creator(creator):
        return False
    # A barn plan the creator bought that is still in force on their own account (the move left it there): paid for.
    return not await _barn_plan_in_force_on(db, personal_workspace_id(creator))


def _covered_creator(row: Optional[Dict[str, Any]]) -> bool:
    """Whether a barn made by this person is one the barn rule covers: a public sign-up, or an account set up as one
    (SIGN_UP_SOURCES), who made it as a barn owner or a horse owner. A creator whose row is gone covers nothing."""
    return (bool(row) and row.get("signup_source") in SIGN_UP_SOURCES
            and _role(row.get("created_barn_as_role")) in BARN_CREATOR_ROLES)


async def _barn_plan_in_force_on(db, account_id: str) -> bool:
    """A paid plan of the barn family in force among the rows filed under this account, judged as
    ``workspace_has_paid`` judges one: active or trialing counts; past due counts only when money was once collected
    and kept for this account. Stripe keeps a plan past due for weeks after a failed charge, the trial's first one
    included, so a plan never charged does not count; one charged for months and then failing a renewal is left to
    the dunning rules, not refused here (independent review, 15 Nov 2026)."""
    rows = await db.subscriptions.find(
        {"barn_id": account_id, "plan_tier_code": {"$in": sorted(ROLE_PLANS[BARN_RULE_ROLE])}},
        {"_id": 0, "id": 1, "status": 1, "plan_tier_code": 1, free_periods.FIELD: 1}).to_list(length=_SCAN)
    at = free_periods.now()
    # A free period counts until its end, as the pointer's plan does (``_in_force_status``).
    in_force = {normalize_subscription_status(row.get("status")) for row in rows
                if is_active(row) and free_periods.in_force(row, at)}
    if in_force - {"past_due"}:
        return True
    return "past_due" in in_force and await _ever_paid(db, account_id)


async def _refused_workspace(db, user: Optional[Dict[str, Any]]) -> Optional[str]:
    """The workspace this gate refuses the person over, or None when it lets them in: their own (``applies_to``, never
    paid) or the barn they manage (the barn rule). The same reads, in the same order, as the refusal has always made."""
    if applies_to(user) and not await has_paid(db, user):
        return personal_workspace_id(user)
    if await barn_payment_required(db, user):
        return user["barn_id"]
    return None


async def _last_plan_is_an_ended_free_period(db, workspace_id: str) -> bool:
    """Whether the workspace's last plan was a free period that has ended. The last plan is the one its pointer names,
    or, once a plan ends and the pointer is cleared (an ended comp, core/comped_plans.py; an ended Stripe plan), the
    one kept as its last inactive plan. Read from the stored end at this instant: no flag, no job."""
    kept = (_SEEN.get() or {}).get(workspace_id)
    barn = kept["barn"] if kept is not None else await db.barns.find_one(
        {"id": workspace_id}, {"_id": 0, "subscription_id": 1, "last_inactive_subscription_id": 1})
    last = (barn or {}).get("subscription_id") or (barn or {}).get("last_inactive_subscription_id")
    if not last:
        return False
    row = (kept or {}).get("row")
    if not row or row.get("id") != last or row.get("barn_id") != workspace_id:
        row = await db.subscriptions.find_one({"id": last, "barn_id": workspace_id},
                                              {"_id": 0, "id": 1, "status": 1, free_periods.FIELD: 1})
    return free_periods.is_free_period(row) and free_periods.state(row, free_periods.now()) == free_periods.ENDED


async def refusal(db, user: Optional[Dict[str, Any]]) -> Optional[str]:
    """What this gate answers the person: None (let in), ``PAYMENT_REQUIRED`` (402, today's refusal) or, with
    FINANCE_FEATURES=free_period on, ``FREE_PERIOD_READ_ONLY`` for a refused workspace whose last plan was a free
    period that ended unpaid: it reads, it does not write, until it pays (decision 2, 15 Dec 2026). The same accounts
    either way (the lead, 15 Dec 2026): the free-period refusal is the payment refusal's other form. With the switch
    off, nothing more is read and the answer is today's."""
    return await _answer(db, lambda: _refused_workspace(db, user))


async def barn_refusal(db, barn_id: Optional[str], *, reader: Dict[str, Any]) -> Optional[str]:
    """What the barn rule answers for this barn whoever asks, as ``refusal`` answers its management: None,
    ``PAYMENT_REQUIRED`` or, with FINANCE_FEATURES=free_period on, ``FREE_PERIOD_READ_ONLY``. For the in-app
    assistant's route, whose questions spend the barn's day (``barn_unpaid``)."""
    async def refused_workspace():
        return barn_id if await barn_unpaid(db, barn_id, reader=reader) else None
    return await _answer(db, refused_workspace)


async def _answer(db, refused_workspace) -> Optional[str]:
    """``refusal``'s answer for the workspace ``refused_workspace()`` names (None: let in)."""
    from core import finance_features
    if not finance_features.enabled(finance_features.FREE_PERIOD):
        return None if await refused_workspace() is None else PAYMENT_REQUIRED
    token = _SEEN.set({})
    try:
        workspace = await refused_workspace()
        if workspace is None:
            return None
        if await _last_plan_is_an_ended_free_period(db, workspace):
            return FREE_PERIOD_READ_ONLY
        return PAYMENT_REQUIRED
    finally:
        _SEEN.reset(token)


async def payment_required(db, user: Optional[Dict[str, Any]]) -> bool:
    return await refusal(db, user) == PAYMENT_REQUIRED


async def free_period_read_only(db, user: Optional[Dict[str, Any]]) -> bool:
    """Whether the person's workspace is read-only because its free period ended unpaid (``refusal``). With the switch
    off it is never so, and nothing is read."""
    from core import finance_features
    if not finance_features.enabled(finance_features.FREE_PERIOD):
        return False
    return await refusal(db, user) == FREE_PERIOD_READ_ONLY


async def own_free_period_read_only(db, user: Optional[Dict[str, Any]]) -> bool:
    """Whether this gate refuses the person over their OWN workspace, read-only because its free period ended unpaid:
    ``refusal``'s first branch (covered by ``applies_to`` and never paid) with the free-period answer, in one reading
    (PR F: the Billing page and the plan it offers ask this once). A refusal over a barn they manage is not this.
    With FINANCE_FEATURES lacking free_period it is never so, and nothing is read."""
    from core import finance_features
    if not finance_features.enabled(finance_features.FREE_PERIOD) or not applies_to(user):
        return False
    if await has_paid(db, user):
        return False
    return await _last_plan_is_an_ended_free_period(db, personal_workspace_id(user))


async def payment_required_and_free_period_read_only(db, user: Optional[Dict[str, Any]]):
    """Both answers from one reading of ``refusal`` (independent review of slice 1b: asking each on its own read the
    refusal twice). With FINANCE_FEATURES lacking free_period: ``payment_required`` as today, and False, nothing more
    read."""
    from core import finance_features
    if not finance_features.enabled(finance_features.FREE_PERIOD):
        return await payment_required(db, user), False
    refused = await refusal(db, user)
    return refused == PAYMENT_REQUIRED, refused == FREE_PERIOD_READ_ONLY


def free_period_read_only_refusal():
    """The refusal of a write in a read-only workspace: 403, the words as a string, the code in its own header."""
    from fastapi import HTTPException
    return HTTPException(status_code=FREE_PERIOD_READ_ONLY_STATUS, detail=FREE_PERIOD_READ_ONLY_DETAIL,
                         headers={REFUSAL_CODE_HEADER: FREE_PERIOD_READ_ONLY})


def _covered(barn: Optional[Mapping[str, Any]], people: Mapping[str, Any], workspace_id: str,
             owner_user_id: Optional[str]) -> bool:
    """Whether this gate's rules cover the workspace (pure, over rows already read): a barn the barn rule covers (made
    by sign-up, by a creator it covers, while it names barn owners), or the own workspace of the plan's holder when
    ``applies_to`` covers them."""
    if barn_rule_on() and (barn or {}).get("source") == BARN_SOURCE and isinstance((barn or {}).get("created_by"), str):
        if _covered_creator(people.get(barn["created_by"])):
            return True
    holder = people.get(owner_user_id) if isinstance(owner_user_id, str) and owner_user_id else None
    return bool(holder) and personal_workspace_id(holder) == workspace_id and applies_to(holder)


def coverage_item(workspace_id: Any, owner_user_id: Any) -> Tuple[Optional[str], Optional[str]]:
    """The (workspace, holder) pair ``workspaces_covered`` answers for, as a free period's row gives them. A part that
    is not a non-empty string (a row changed outside the routes) reads as None, so every row has a pair to look up."""
    return (workspace_id if isinstance(workspace_id, str) and workspace_id else None,
            owner_user_id if isinstance(owner_user_id, str) and owner_user_id else None)


async def workspaces_covered(db, items: Iterable[Tuple[Optional[str], Optional[str]]]
                             ) -> Dict[Tuple[Optional[str], Optional[str]], bool]:
    """For each (workspace, holder) pair (``coverage_item``), keyed by that pair: whether this gate refuses the
    workspace once it has no paid plan, so that its free period's end changes something. Covered by its rules
    (``_covered``, judged by that row's own holder) and never paid: a workspace money was once collected for (and kept)
    is let in by ``workspace_has_paid`` (``_ever_paid``), so nothing changes for it (third independent review). A row
    that names no workspace is no workspace's plan: not covered. One read of the barns, one of the people, then the
    payment reads for each covered workspace once, together."""
    items = list(dict.fromkeys(coverage_item(w, o) for w, o in items))
    named = [(w, o) for w, o in items if w]
    ids = sorted({w for w, _ in named})
    barns = {b["id"]: b for b in await db.barns.find({"id": {"$in": ids}}, {
        "_id": 0, "id": 1, "source": 1, "created_by": 1}).to_list(length=None)} if ids else {}
    wanted = {o for _, o in named if o}
    wanted |= {b["created_by"] for b in barns.values() if isinstance(b.get("created_by"), str)}
    people = {p["id"]: p for p in await db.users.find({"id": {"$in": sorted(wanted)}}, {
        "_id": 0, "password_hash": 0}).to_list(length=None)} if wanted else {}
    by_rules = {(w, o): _covered(barns.get(w), people, w, o) for w, o in named}
    to_read = sorted({w for (w, _), c in by_rules.items() if c})
    paid = dict(zip(to_read, await asyncio.gather(*(_ever_paid(db, w) for w in to_read))))
    return {item: bool(by_rules.get(item)) and not paid[item[0]] for item in items}


async def workspace_covered(db, workspace_id: Any, owner_user_id: Any = None) -> bool:
    """``workspaces_covered`` for one workspace and holder."""
    item = coverage_item(workspace_id, owner_user_id)
    return (await workspaces_covered(db, [item]))[item]
