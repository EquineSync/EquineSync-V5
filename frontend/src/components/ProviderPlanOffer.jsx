// #1618 (lead's ruling, 9 Dec 2026): a provider on their own account with no paid plan can choose the Provider plan on
// My Membership. The locked cards on the provider dashboard and the Invoices page link here. One Provider plan
// (FD-2026-09-28-38): the catalog's service_provider_premium, bought through the same Checkout sign-up uses
// (POST /subscriptions/checkout). The server keeps every billing rule, the trial included: an invited provider has
// none, and the page is not told which applies, so nothing here promises a trial or a charge today. Stripe's
// Checkout states both before anything is paid.
import React, { createContext, useCallback, useContext, useEffect, useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { Card } from "./Primitives";
import PurchaseTerms from "./PurchaseTerms";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { SERVICE_PROVIDER_ROLES } from "../lib/roleLanding";
import { isNativeShell, STORE_BILLING_UNAVAILABLE_NOTE } from "../lib/nativeShell";
import { storeBillingAvailable } from "../native/storeBilling";
import { checkoutableCycles, formatCents, priceCentsForCycle, CYCLE_BUTTON, CYCLE_SUFFIX } from "../lib/subscriptionBilling";

export const PROVIDER_PLAN = "service_provider_premium";
// Where a provider chooses the Provider plan (the sidebar's "My Membership").
export const PROVIDER_PLAN_PATH = "/billing/subscription";

// Lead's ruling of 9 Dec 2026: no screen offers a web plan purchase that POST /subscriptions/checkout would refuse
// because live Checkout is closed. GET /subscriptions/me says whether it would open (`checkout_open`, the predicate that
// endpoint's guard asks); anything else, an absent field included, reads as closed. It governs the web's Stripe
// Checkout only: inside the app the store's own sheet is used, so nothing is read there.
export const checkoutOpen = (me) => me?.checkout_open === true;

const CheckoutScope = createContext(null);

// Whether My Membership has something for a provider's locked card to lead to: the Provider plan's offer (the same rule
// that page uses) or the payment of a plan chosen at sign-up, which that page shows on its own card.
export const membershipOffersPlan = (user, me) =>
  Boolean(me?.account?.plan_awaiting_payment) || providerPlanOffered({ user, me, ownOnly: true });

// A page's plan links share one read of GET /subscriptions/me, made only once a link is to be shown, so a provider
// whose cards are all unlocked never asks. A link outside this scope shows nothing.
export function ProviderCheckoutScope({ children }) {
  const native = isNativeShell();
  const [wanted, setWanted] = useState(false);
  const [me, setMe] = useState(null);
  const { user, capture, requestConfig } = useOperationalContext(() => setMe(null));
  useEffect(() => {
    if (!wanted || native) return;
    const current = capture();
    if (!current()) return;   // the page's person or barn has changed: nothing is read for it
    api.get("/subscriptions/me", requestConfig)
      .then(({ data }) => { if (current()) setMe(data || null); })
      .catch(() => {});   // unread: it stays closed
  }, [wanted, native, capture, requestConfig]);
  const want = useCallback(() => setWanted(true), []);
  // Inside the app My Membership sells through the store's own sheet, and only in a build that has a store key; a build
  // without one shows that in-app subscriptions are not available, so no card sends anyone there.
  const open = native ? storeBillingAvailable() : (checkoutOpen(me) && membershipOffersPlan(user, me));
  const value = useMemo(() => ({ open, want }), [open, want]);
  return <CheckoutScope.Provider value={value}>{children}</CheckoutScope.Provider>;
}

// The way from a card the Provider plan unlocks to the page where it is chosen. Shown only beside the locked wording
// (a capability that is not yet available is not opened by any plan, so it gets no link), and only while the plan can
// be bought there. `lead` is the card's own sentence about upgrading; it shows only with the link, so no card tells a
// provider to upgrade where nothing can be chosen.
export function ProviderPlanLink({ testid, lead }) {
  const scope = useContext(CheckoutScope);
  const want = scope?.want;
  useEffect(() => { if (want) want(); }, [want]);
  if (!scope?.open) return null;
  return (
    <>
      {lead ? <span data-testid={`${testid}-lead`}> {lead}</span> : null}
      <div>
        <Link to={PROVIDER_PLAN_PATH} data-testid={testid} className="mt-2 inline-block underline underline-offset-4 text-equine-ink">
          Choose the Provider plan on My Membership
        </Link>
      </div>
    </>
  );
}

// The locked wording is shown for every state but "granted" and "disabled_pending_verification" (each card's copy
// falls back to it), so the link is shown with it.
export const showsPlanLink = (state) => state !== "granted" && state !== "disabled_pending_verification";
// Plans that are not a paid plan: holding one leaves the Provider plan to choose. The page's LOCAL_FREE_TIERS.
const FREE_TIERS = new Set(["free", "service_provider_free"]);

// An account the server holds for review (core/auth.py pending_account_blocked): marked pending, or a marketplace
// sign-up in a reviewed role with no status at all (the same reading as lib/roleLanding.js). It may read its own
// subscription but not the plan list, and Checkout refuses it.
export const awaitingReview = (user) => {
  const status = String(user?.role_status || "").toLowerCase();
  return status === "pending_review" || (!status && user?.signup_source === "marketplace" && user?.role === "service_provider");
};

// Whether a provider reading their own account is offered the Provider plan, by what the server said of it:
// - only a provider, on their own account (a manager's or a barn's page is not theirs);
// - no paid plan of their own: none, or a free one;
// - nothing that Checkout would refuse or answer differently: no paid Stripe plan in force, the Provider plan not among
//   the tiers refused, and no plan chosen at sign-up still awaiting payment (its own card offers that payment). A
//   debt hides it only where the page's plan grid is held too (settleFirst): a fee owed beside a live plan is paid on
//   its own card first. Any other debt goes on the plan's Checkout, as the debt card says;
// - an account that was rejected is offered nothing (Checkout refuses it).
export function providerPlanOffered({ user, me, ownOnly, nativeShell = false }) {
  if (!ownOnly || !me || !SERVICE_PROVIDER_ROLES.includes(user?.role)) return false;
  if (String(user?.role_status || "").toLowerCase() === "rejected") return false;
  const sub = me.subscription || null;
  if (sub && !FREE_TIERS.has(sub.plan_tier_code)) return false;
  if (me.stripe_plan_in_force || (me.plan_in_force_tiers || []).includes(PROVIDER_PLAN)) return false;
  if (me.account?.plan_awaiting_payment) return false;
  if (!nativeShell && me.debt?.fee_only) return false;
  return true;
}

export default function ProviderPlanOffer({ plan, plansUnread, nativeShell, storeBilling, checkoutOpen: open, heldForReview, busyAction, onPay,
  offline = false }) {
  const describedBy = useId();
  // A plan list that was read and does not list the Provider plan: it is not sold here, so nothing is offered.
  if (!plan && !plansUnread) return null;
  // On the web while Checkout would refuse (a live key with the live switch off): nothing new shows.
  if (!nativeShell && !open) return null;
  const name = plan?.name || "Provider";
  const cycles = plan ? checkoutableCycles(plan) : [];
  let body;
  if (heldForReview) {
    // Checkout refuses an account awaiting review, and the plan list is refused to it, so no button is offered and
    // the unread list is not called a failure.
    body = (
      <p className="mt-2 text-sm text-equine-inkMuted" data-testid="subscription-provider-plan-after-review">
        You can choose the {name} plan once your account has been approved.
      </p>
    );
  } else if (!plan && plansUnread) {
    body = (
      <p className="mt-2 text-sm text-equine-inkMuted" data-testid="subscription-provider-plan-unread">
        The Provider plan could not be loaded. Refresh to try again.
      </p>
    );
  } else if (nativeShell && !storeBilling) {
    // The app without store billing: the same note the plan grid gives, never a button that can only refuse.
    body = (
      <p className="mt-2 text-sm text-equine-inkMuted" data-testid="subscription-provider-plan-store-unavailable">
        {STORE_BILLING_UNAVAILABLE_NOTE}
      </p>
    );
  } else if (nativeShell) {
    // Inside the app the store's own sheet states the price and any trial, so this card claims neither.
    body = (
      <button
        type="button"
        onClick={() => onPay(PROVIDER_PLAN, "monthly")}
        disabled={Boolean(busyAction)}
        data-testid="subscription-provider-plan-store-btn"
        className="mt-4 px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-2"
      >
        {busyAction === `store:${PROVIDER_PLAN}` ? "Opening…" : `Choose ${name}`} <ArrowRight className="w-3.5 h-3.5" />
      </button>
    );
  } else if (cycles.length > 0) {
    body = (
      <>
        <p className="mt-2 text-[15px] text-equine-inkMuted leading-relaxed">
          Choosing it starts a Stripe Checkout. Checkout shows what you pay today before you confirm.
        </p>
        <div className="mt-4 space-y-3" data-testid="subscription-provider-plan-cycles">
          {cycles.map((cycle) => {
            const price = priceCentsForCycle(plan, cycle);
            return (
              <div key={cycle} className="flex flex-wrap items-center gap-x-4 gap-y-2">
                <button
                  type="button"
                  onClick={() => onPay(PROVIDER_PLAN, cycle)}
                  disabled={Boolean(busyAction) || offline}
                  data-testid={`subscription-provider-plan-btn-${cycle}`}
                  aria-describedby={`${describedBy}-price-${cycle} ${describedBy}-terms-${cycle}`}
                  className="px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-2"
                >
                  {busyAction === `checkout:${PROVIDER_PLAN}:${cycle}` ? "Opening…" : `Continue to ${CYCLE_BUTTON[cycle]} Payment`}
                  <ArrowRight className="w-3.5 h-3.5" />
                </button>
                {price != null && (
                  <span id={`${describedBy}-price-${cycle}`} className="text-sm text-equine-inkMuted" data-testid={`subscription-provider-plan-price-${cycle}`}>
                    {formatCents(price)} {CYCLE_SUFFIX[cycle]}
                  </span>
                )}
                {/* Terms 4.8 (#1594): beside each button, before it is pressed. */}
                <PurchaseTerms cycle={cycle} here id={`${describedBy}-terms-${cycle}`} testid={`subscription-provider-plan-terms-${cycle}`}
                  className="basis-full text-sm text-equine-inkMuted leading-relaxed" linkClassName="underline text-equine-ink" />
              </div>
            );
          })}
        </div>
      </>
    );
  } else {
    body = (
      <p className="mt-2 text-sm text-equine-inkMuted" data-testid="subscription-provider-plan-unavailable">
        This plan can&apos;t be paid for online yet. Contact EquineSync support and we&apos;ll set it up.
      </p>
    );
  }
  return (
    <Card hover={false} className="mb-10 max-w-2xl" data-testid="subscription-provider-plan">
      <div className="label-eyebrow mb-2">Choose a Plan</div>
      <div className="font-display text-2xl text-equine-ink" data-testid="subscription-provider-plan-name">{name}</div>
      {body}
    </Card>
  );
}
