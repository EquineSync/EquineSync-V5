"""Which account a subscription bills.

Security rule (27 Oct 2026): a person who does not manage a facility never
bills it. Their checkout, free or paid, attaches to their own billing
workspace, and no checkout session or subscription metadata can repoint a
facility barn to a subscription its owner could not have bought for it.

The personal workspace is the standalone account derived from the user id,
the same ``acct_owner_...`` id an individual owner's plan and an FD-44 signup's
private workspace already use, so a solo signup whose barn is that private
workspace keeps finalizing there without an admin role.
"""
from typing import Any, Dict, Iterable, Optional

from core.account_context import standalone_owner_membership_from_user
from core.barn_scope import BARN_MANAGEMENT_ROLES, role_of


def personal_workspace_id(user: Dict[str, Any]) -> str:
    return standalone_owner_membership_from_user(user)["account_id"]


def manages_own_barn(user: Optional[Dict[str, Any]]) -> bool:
    """True when the user's current barn is theirs to bill: they manage it,
    or it is their own private workspace."""
    barn_id = (user or {}).get("barn_id")
    if not barn_id:
        return False
    return role_of(user) in BARN_MANAGEMENT_ROLES or barn_id == personal_workspace_id(user)


def is_personal_row(barn: Dict[str, Any]) -> bool:
    """Whether a barns row is a person's own account, not a barn."""
    return (barn.get("billing_scope") == "standalone_individual_owner" or barn.get("account_type") == "individual_owner"
            or str(barn.get("id") or "").startswith("acct_owner_"))


_is_personal_row = is_personal_row


async def may_bill_barn(db, user: Optional[Dict[str, Any]], barn_id: Optional[str]) -> bool:
    """Whether a subscription bought by ``user`` may point ``barn_id`` at it."""
    if not user or not barn_id:
        return False
    if barn_id == personal_workspace_id(user):
        return True
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "id": 1, "billing_scope": 1, "account_type": 1,
                                                     "owner_user_id": 1})
    if barn and _is_personal_row(barn):
        return barn.get("owner_user_id") == user.get("id")
    if role_of(user) in BARN_MANAGEMENT_ROLES and user.get("barn_id") == barn_id:
        return True
    # Otherwise where the read path places them (core/barn_members.first_rows): at their home barn their home role
    # decides, at another barn their first active row there, so a corrected row doesn't count at its old barn and a
    # person acting there by a groom row doesn't pass on a later manager row. Placement only: account status is
    # judged as before, because webhooks replay this on stored rows and a later status change mustn't repoint a
    # subscription bought while the person managed the barn (#1351 review).
    if not user.get("id"):
        return False
    from core.barn_members import first_rows
    from core.tenancy import resolve_barn_id
    stored = await db.users.find_one({"id": user["id"]}, {"_id": 0, "barn_id": 1, "role": 1})
    if stored and resolve_barn_id(stored) == barn_id:
        return role_of(stored) in BARN_MANAGEMENT_ROLES
    row = (await first_rows(db, barn_id, [user["id"]])).get(user["id"])
    return bool(row) and row.get("role") in BARN_MANAGEMENT_ROLES


async def billing_barn_for(db, barn_id: Optional[str], owner_user_id: Optional[str]) -> Optional[str]:
    """The barn a subscription from a checkout session may point at: the
    session's barn when its buyer may bill it, otherwise the buyer's own
    workspace. A session without a buyer (older sessions) keeps its barn."""
    if not barn_id or not owner_user_id:
        return barn_id
    user = await db.users.find_one({"id": owner_user_id}, {"_id": 0})
    if not user:
        return barn_id
    return barn_id if await may_bill_barn(db, user, barn_id) else personal_workspace_id(user)


async def subscription_holds_barn(db, barn_id: Optional[str], subscription_ids: Iterable[Optional[str]], *,
                                  session=None) -> bool:
    """Whether a subscription may write a barn's billing mirrors (dunning,
    entitlements, usage limits, its pointer on a replay): the barn points at
    it, or it is the subscription the barn last let go. A row attached to a
    facility before the fix, while the facility points at the manager's plan,
    holds nothing. A barn with no row yet is held by whoever creates it."""
    ids = {i for i in subscription_ids if i}
    if not barn_id or not ids:
        return False
    joined = {"session": session} if session is not None else {}   # every other caller's read stays as it was
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1, "last_inactive_subscription_id": 1},
                                   **joined)
    if not barn:
        return True
    pointer = barn.get("subscription_id")
    if pointer in ids:
        return True
    return pointer is None and barn.get("last_inactive_subscription_id") in ids


# What a person is told where their own billing cannot be shown or opened because its Stripe customer is held by
# another account too (``customer_on_another_account``): the portal, the fee Checkout, and a debt whose fee was
# billed on an invoice not shown to them. One sentence, so each place says the same.
CUSTOMER_SHARED_MESSAGE = "This billing account needs a review before it can be managed online. Contact EquineSync support."


async def customer_on_another_account(db, customer_id: Optional[str], account_id: Optional[str], *,
                                      also: Iterable[Optional[str]] = ()) -> bool:
    """Whether this Stripe customer also belongs to an account other than ``account_id``: it sits on another barns
    row, or a subscription billed to another account carries it.

    The one definition (lead, 13 Nov 2026), used where a person's own billing is opened or cancelled: the Stripe
    portal for a plan of their own, and account deletion. Before 27 Oct 2026 a non-manager's checkout could stamp its
    customer on a facility's row, so a customer id alone does not say whose billing it is.

    ``also`` names accounts that do not count as another, beside ``account_id``. One caller passes it, and every
    other gets the definition unchanged (the group lead's ruling, 18 Nov 2026, a narrowing of the shared-customer
    refusal; #960 round six, F1). ``core.barn_plan``'s move takes a barn plan's Stripe customer to the barn its buyer
    creates, while a plan that ended on the buyer's own account stays filed there carrying that customer. By this
    definition that customer is then always another account's, so the owner could never pay, from their own billing
    view, the fee of the debt that keeps their barn restricted. The fee-only Checkout leaves out that one barn: the
    barn the debt's row records it holds, and only for a person who may bill that barn today, so it shows them
    nothing they cannot already open as the barn's manager (``routes.subscriptions._refuse_fee_on_a_shared_customer``).
    A third account holding the customer still answers yes."""
    if not customer_id:
        return False
    left_out = [account_id, *[account for account in also if account]]
    other = {"$ne": account_id} if len(left_out) == 1 else {"$nin": left_out}
    if await db.barns.find_one({"stripe_customer_id": customer_id, "id": other}, {"_id": 1}):
        return True
    return bool(await db.subscriptions.find_one({"stripe_customer_id": customer_id, "barn_id": other}, {"_id": 1}))
