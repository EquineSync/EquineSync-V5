// Phase 15.C — Subscription Billing Portal
// ---------------------------------------------------------------------------
// Lives at /billing/subscription. Distinct from /billing (Phase 9 invoices —
// see pages/Billing.jsx; untouched). Facility subscriptions remain
// barn-management scoped. Everyone else who can hold a plan of their own (an
// owner, a trainer, a provider, a rider) sees and manages only that plan, never
// the barn's (13 Nov 2026; the server decides which account each read returns).
// A manager who also holds a plan of their own sees it in a second card.
//
// Reads:
//   GET /api/subscriptions/me        (status, plan tier, period, trial)
//   GET /api/billing/usage           (soft-warn usage meters)
//   GET /api/billing/plans           (catalog for the "Change Plan" picker)
//
// Writes:
//   POST /api/subscriptions/checkout         (change plan / resume)
//   POST /api/subscriptions/customer-portal  (manage card / cancel)
//   POST /api/subscriptions/reinstatement-fee/checkout  (the fee alone, no plan)
//
// FD-2026-09-11-03: inside the Capacitor shell the same page sells through
// store billing (native/storeBilling.js: RevenueCat paywall, restore,
// Customer Center) and the backend learns the result through the RevenueCat
// webhook. One account holds one active subscription from one source, and the
// source that sold it manages it: a web-bought subscription shows a neutral
// note inside the shell, a store-bought one shows "managed through the store"
// on the web with no Stripe portal.
//
// Soft-enforcement only. Usage meters change accent color past 80% / 100% but
// never disable any CTA. All copy stays within the approved EquineSync brand
// palette — no matte black, no champagne aesthetics, no new tokens.
import React, { useCallback, useEffect, useId, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import {
  CheckCircle2, ExternalLink, RefreshCw, ArrowRight, Sparkles,
  AlertTriangle, CalendarClock,
} from "lucide-react";

import { api, fmtDate as fmtDateShared } from "../lib/api";
import { offlineAware, useOnline } from "../lib/onlineRequired";
import OnlineRequiredNote from "../components/OnlineRequiredNote";
import { useAuth } from "../context/AuthContext";
import { useRefreshWhenPaid } from "../components/PaymentGate";
import { isMinorAccount, riderAgeUnknown } from "../lib/billingAccess";
import { canManageBilling } from "../lib/permissions";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import AddOnCatalogCard from "../components/AddOnCatalogCard";
import PurchaseTerms from "../components/PurchaseTerms";
import { isNativeShell, NATIVE_BILLING_NOTE, STORE_BILLING_UNAVAILABLE_NOTE, storeManagedNote } from "../lib/nativeShell";
import {
  STORE_PROVIDERS, storeBillingAvailable, presentStorePaywall, restoreStorePurchases,
  openStoreCustomerCenter, waitForStoreSubscription,
} from "../native/storeBilling";
import BusinessReadinessPanel from "../components/BusinessReadinessPanel";
import SubscriptionDebtCard from "../components/SubscriptionDebtCard";
import ProviderPlanOffer, { PROVIDER_PLAN, awaitingReview, checkoutOpen, providerPlanOffered } from "../components/ProviderPlanOffer";
import { Card, PageHeader, SectionEyebrow, StatusPill } from "../components/Primitives";
import { BrandLoader } from "../components/BrandLoader";
import {
  STATUS_LABEL, STATUS_TONE, RESUMABLE_STATUSES, PLAN_IN_FORCE_NOTE, PLAN_BUYER_GONE_NOTE, SUPPORT_EMAIL, NO_PLAN_NAME, FREE_PLAN_NAME, NO_PLAN_YET,
  SUBSCRIBABLE_TIERS, sortPlans, formatCents, daysUntil,
  isPlanCheckoutable, checkoutableCycles, firstAvailableCycle, planCycles, storeCycles, priceCentsForCycle, cycleSavingsPct,
  CONTACT_SALES_MAILTO, CYCLE_BUTTON, CYCLE_LABEL, CYCLE_SENTENCE, CYCLE_SUFFIX, CYCLE_TITLE,
} from "../lib/subscriptionBilling";

// Gate 7: manual/free access tiers never go through Stripe. Mirrors the
// backend's LOCAL_FREE_TIERS in routes/subscriptions.py.
const LOCAL_FREE_TIERS = new Set(["free", "service_provider_free"]);

// A refusal's words: detail is a string on most routes and {code, message} on the coded ones (a store-managed plan,
// a billing account that needs review). Never hand an object to a toast or to JSX.
// Checkout refusals that mean this page is showing something no longer true.
const REREAD_AFTER = new Set(["checkout_terms_changed", "plan_already_in_force", "checkout_plan_just_confirmed"]);

const refusalWords = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail) return detail;
  return (detail && typeof detail === "object" && typeof detail.message === "string" && detail.message) || fallback;
};

// G1 A17: the shared formatter reads a date-only value as a local day.
const fmtDate = (iso) => (iso ? fmtDateShared(iso) : "—");
// A free period's end, in UTC to the minute, as the set-up email and the admin screen write it ("Mar 1, 2027, 5:00 PM
// UTC"), so the day does not move with the reader's time zone.
const fmtUtc = (iso) => {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? String(iso)
    : `${at.toLocaleString("en-US", { timeZone: "UTC", dateStyle: "medium", timeStyle: "short" })} UTC`;
};

// PR F (the lead on #2136, 7882733336): what the page says about a free period is the server's answer
// (free_period_notice: the gate's own words once it has ended unpaid, the notice's words while one is due), so the page
// and the gate cannot disagree. Nothing is drawn when the server says nothing. Choose a Plan goes to where this page
// offers a plan: its plan choice in whatever form (the plan grid, or the store's plans in the app), or the card of the
// plan the person chose when they signed up.
const PLAN_CHOICES = ['[data-testid="subscription-plan-choice"]', '[data-testid="subscription-own-no-plan"]'];
function goToPlanChoice() {
  const where = PLAN_CHOICES.map((sel) => document.querySelector(sel)).find(Boolean);
  where?.scrollIntoView?.({ behavior: "smooth", block: "start" });
}
function FreePeriodNotice({ notice }) {
  if (notice?.state === "ending") {
    return (
      <Card hover={false} className="mb-6" data-testid="subscription-free-period-ending">
        <p className="text-[15px] text-equine-ink leading-relaxed">{notice.message}</p>
      </Card>
    );
  }
  if (notice?.state === "ended") {
    return (
      <Card hover={false} className="mb-6 border-equine-clay/40" data-testid="subscription-free-period-ended">
        <p className="text-[15px] text-equine-ink leading-relaxed">{notice.message}</p>
        <button
          type="button"
          className="mt-3 px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover transition-colors inline-flex items-center gap-1.5"
          onClick={goToPlanChoice}
        >
          Choose a Plan
        </button>
      </Card>
    );
  }
  return null;
}

export default function SubscriptionBilling() {
  const { user } = useAuth();
  if (!user || isMinorAccount(user) || riderAgeUnknown(user)) return <p role="status">Billing is not available on this account.</p>;
  return <SubscriptionBillingWorkspace key={JSON.stringify([user.id, user.barn_id, user.role, user.minor_status])} />;
}

function SubscriptionBillingWorkspace() {
  const { user } = useAuth();
  // #1754: the Resume card's renewal words, named by each cycle button that can start a Checkout.
  const resumeTermsId = useId();
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [me, setMe] = useState(null);          // { barn_id, subscription, account }
  const [ownMe, setOwnMe] = useState(null);    // a manager's own account (scope "own"), beside the barn's
  const [usage, setUsage] = useState(null);    // { plan_tier_code, usage, feature_flags }
  const [plans, setPlans] = useState([]);
  // The plan read decides the page. Usage and the plan list are read beside it; when one fails, its section is left
  // out and the failure is said, but the plan and Manage in Stripe stay.
  const [usageUnread, setUsageUnread] = useState(false);
  const [plansUnread, setPlansUnread] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [busyAction, setBusyAction] = useState(""); // "portal" | "checkout:<tier>:<cycle>" | "store:<tier>" | "restore" | "store-manage"
  // FF-03-R008: a Stripe Checkout and the reinstatement fee need a connection, so both are turned off, with the
  // reason, while there is none. A purchase in the app goes through the store, which says so itself.
  const online = useOnline();
  const [params, setParams] = useSearchParams();
  const { capture, requestConfig, locked } = useOperationalContext(() => { setMe(null); setOwnMe(null); setUsage(null); setPlans([]); setUsageUnread(false); setPlansUnread(false); });
  useRefreshWhenPaid(me?.subscription?.status, me?.subscription);
  const managesBilling = canManageBilling(user);   // booleans, so load() does not depend on the user object's identity
  const isHorseOwner = user?.role === "horse_owner";

  const load = useCallback(async () => {
    const current = capture();
    if (!current()) return;
    setErr("");
    try {
      // The three reads start together, as before, and are judged apart: the plan decides the page.
      const [meR, uR, pR] = await Promise.allSettled([
        api.get("/subscriptions/me", requestConfig),
        api.get("/billing/usage", requestConfig),
        api.get("/billing/plans", requestConfig),
      ]);
      if (!current()) return;
      if (meR.status === "rejected") throw meR.reason;
      setMe(meR.value.data);
      setUsage(uR.status === "fulfilled" ? uR.value.data : null);
      setUsageUnread(uR.status === "rejected");
      setPlans(pR.status === "fulfilled" ? sortPlans(pR.value.data) : []);
      setPlansUnread(pR.status === "rejected");
      // A refused or failed usage or plan-list read (an account held for review may read /subscriptions but not
      // /billing) never hides the plan or Manage in Stripe. Someone reading only their own plan is shown neither
      // section, so for them it is not an error at all; for everyone else it is said, and that section is left out.
      const ownOnlyReader = meR.value.data?.account?.scope === "own" && !isHorseOwner;
      const unread = ownOnlyReader ? null : [uR, pR].find((read) => read.status === "rejected");
      if (unread) setErr(refusalWords(unread.reason, "Some billing details could not be loaded. Refresh to try again."));
    } catch (e) {
      if (!current()) return;
      setErr(refusalWords(e, "Could not load your subscription."));
      return;
    }
    // Barn management reads the barn's plan above. A manager can also hold a plan of their own; it is read on its own,
    // and a failure here leaves the barn's page as it is.
    if (!managesBilling) { if (current()) setOwnMe(null); return; }
    try {
      const { data } = await api.get("/subscriptions/me", { ...requestConfig, params: { scope: "own" } });
      if (current()) setOwnMe(data);
    } catch {
      // Not null: a read that failed is not "no account of their own", and what it may owe is unknown (#960).
      if (current()) setOwnMe({ unread: true });
    }
  }, [capture, requestConfig, managesBilling, isHorseOwner]);

  useEffect(() => {
    (async () => {
      const current = capture();
      setLoading(true);
      await load();
      if (current()) setLoading(false);
    })();
  }, [load, capture]);

  const refresh = useCallback(async () => {
    const current = capture();
    if (!current()) return;
    setRefreshing(true);
    await load();
    if (current()) setRefreshing(false);
  }, [load, capture]);

  // FD-2026-09-11-03: inside the native shell subscriptions are bought and
  // managed through store billing; the Stripe portal and Stripe Checkout are
  // web-only. A shell build without an SDK key offers nothing to buy.
  const nativeShell = isNativeShell();
  const storeBilling = nativeShell && storeBillingAvailable();
  const checkoutOffline = !online && !nativeShell;

  // scope "own" opens the portal for a manager's own plan; with none the server picks the caller's account.
  const openPortal = useCallback(async (scope) => {
    const current = capture();
    if (nativeShell || !current()) return;
    setBusyAction(scope === "own" ? "portal:own" : "portal");
    try {
      const { data } = await api.post("/subscriptions/customer-portal", {
        origin_url: window.location.origin,
        ...(scope === "own" ? { scope: "own" } : {}),
      }, requestConfig);
      if (current()) window.location.assign(data.url);
    } catch (e) {
      if (!current()) return;
      toast.error(refusalWords(e, "Could not open the Stripe portal."));
      setBusyAction("");
    }
  }, [nativeShell, capture, requestConfig]);

  // The purchase step inside the shell: RevenueCat's paywall for the tier's
  // offering runs the native purchase sheet; the backend confirms through
  // the webhook, so we wait for /subscriptions/me to show the store row.
  const launchStorePurchase = useCallback(async (tier) => {
    const current = capture();
    if (!current()) return;
    if (!storeBilling) {
      toast.error(STORE_BILLING_UNAVAILABLE_NOTE);
      return;
    }
    setBusyAction(`store:${tier}`);
    try {
      const result = await presentStorePaywall(tier);
      if (!current()) return;
      const outcome = result?.outcome;
      if (outcome === "purchased" || outcome === "restored") {
        toast.message(outcome === "purchased" ? "The store reported a purchase. Waiting for subscription confirmation…" : "The store reported a restore. Waiting for subscription confirmation…");
        const confirmed = await waitForStoreSubscription({ planCode: tier, isCurrent: current, requestConfig });
        if (!current()) return;
        if (!confirmed) toast.message("Subscription confirmation is still pending. Check your store account before trying another purchase.");
        await load();
      } else if (outcome === "unavailable") {
        toast.error("This plan is not available in the app yet.");
      } else if (outcome !== "cancelled" && outcome !== "not_presented") {
        toast.error("We couldn't confirm the purchase outcome. Check your store account before trying again.");
      }
    } catch {
      if (current()) toast.error("We couldn't confirm the purchase outcome. Check your store account before trying again.");
    } finally {
      if (current()) setBusyAction("");
    }
  }, [storeBilling, load, capture, requestConfig]);

  const restoreFromStore = useCallback(async () => {
    const current = capture();
    if (!current()) return;
    setBusyAction("restore");
    try {
      const result = await restoreStorePurchases();
      if (!current()) return;
      if (result?.restored === true) {
        toast.message("Restore requested. Waiting for subscription confirmation…");
        const confirmed = await waitForStoreSubscription({ isCurrent: current, requestConfig });
        if (!current()) return;
        if (!confirmed) toast.message("Subscription confirmation is still pending. Check your store account before trying another purchase.");
      } else {
        toast.message("We couldn't confirm a restored subscription. Check your store account and refresh to check again.");
      }
      await load();
    } catch {
      if (current()) toast.message("We couldn't confirm a restored subscription. Check your store account and refresh to check again.");
    } finally {
      if (current()) setBusyAction("");
    }
  }, [load, capture, requestConfig]);

  const manageInStore = useCallback(async () => {
    const current = capture();
    if (!current()) return;
    setBusyAction("store-manage");
    try {
      const { opened } = await openStoreCustomerCenter();
      if (!current()) return;
      if (!opened) toast.error("Could not open subscription management.");
      await load();
    } finally {
      if (current()) setBusyAction("");
    }
  }, [load, capture]);

  // Sign-up inside the shell hands the chosen tier to this page
  // (?store_tier=<plan code>); the paywall opens once the page has loaded.
  const storeTierParam = params.get("store_tier");
  useEffect(() => {
    if (loading || !storeTierParam || !nativeShell) return;
    setParams({}, { replace: true });
    launchStorePurchase(storeTierParam);
  }, [loading, storeTierParam, nativeShell, launchStorePurchase, setParams]);

  // scope "own" pays the fee on a manager's own plan; with none the server picks the caller's account, as it does
  // for the debt it showed them.
  const payReinstatementFee = useCallback(async (scope) => {
    const current = capture();
    if (!current() || !online) return;
    setBusyAction(scope === "own" ? "reinstatement-fee:own" : "reinstatement-fee");
    try {
      const { data } = await api.post("/subscriptions/reinstatement-fee/checkout", {
        origin_url: window.location.origin,
        ...(scope === "own" ? { scope: "own" } : {}),
      }, requestConfig);
      if (current()) window.location.assign(data.url);
    } catch (e) {
      if (!current()) return;
      toast.error(offlineAware(e, e?.response?.data?.detail || "Could not start checkout."));
      setBusyAction("");
    }
  }, [capture, requestConfig, online]);

  // `expectedTrialDays`: the trial the pay card told the person this Checkout carries. Checkout refuses if that is
  // no longer so (another tab completed a trial since this page loaded), and the page then reads again.
  const launchCheckout = useCallback(async (tier, cycle, expectedTrialDays) => {
    const current = capture();
    if (!current()) return;
    if (nativeShell) {
      await launchStorePurchase(tier);
      return;
    }
    if (!online) return;
    const key = `checkout:${tier}:${cycle}`;
    setBusyAction(key);
    try {
      const { data } = await api.post("/subscriptions/checkout", {
        plan_tier_code: tier,
        billing_cycle: cycle,
        origin_url: window.location.origin,
        ...(Number.isInteger(expectedTrialDays) ? { expected_trial_days: expectedTrialDays } : {}),
      }, requestConfig);
      if (current()) window.location.assign(data.url);
    } catch (e) {
      if (!current()) return;
      toast.error(offlineAware(e, refusalWords(e, "Could not start checkout.")));
      setBusyAction("");
      // What the page said is out of date (the terms changed, or a plan is in force now): show what is true.
      if (REREAD_AFTER.has(e?.response?.data?.detail?.code)) load();
    }
  }, [nativeShell, launchStorePurchase, capture, requestConfig, load, online]);

  // Phase 15.C — guard against a 500 from /subscriptions/checkout when the
  // backend `plans` row is missing its STRIPE_PRICE_* IDs. Surface a
  // "Billing Setup Pending" state instead of letting the user click into a
  // server error. Memoized above the early-return so hook order stays stable.
  const planTier = me?.subscription?.plan_tier_code || usage?.plan_tier_code || "free";
  const currentPlan = useMemo(
    () => plans.find((p) => p.tier_code === planTier) || null,
    [plans, planTier],
  );

  if (locked) return <p role="status">Billing is locked. Reopen after signing in.</p>;

  if (loading) {
    return (
      <div data-testid="subscription-billing-page" className="pb-20 lg:pb-8">
        <BrandLoader label="Loading your subscription…" />
      </div>
    );
  }

  const sub = me?.subscription || null;
  const refreshButton = (
    <button
      onClick={refresh}
      disabled={refreshing}
      data-testid="subscription-refresh-btn"
      className="inline-flex items-center gap-1.5 text-sm uppercase tracking-[0.06em] text-equine-inkMuted hover:text-equine-ink transition-colors px-3 py-1.5 rounded-full border border-equine-graphite/40 hover:border-equine-icy/50"
    >
      <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? "animate-spin" : ""}`} />
      {refreshing ? "Refreshing…" : "Refresh"}
    </button>
  );
  // Someone reading their own account who is not a horse owner (a trainer, a provider, a rider): they see their own
  // plan and manage it in Stripe, with no barn usage and no plan grid. Horse owners keep the page they had.
  const ownOnly = me?.account?.scope === "own" && !isHorseOwner;
  // #1618: a provider with no paid plan of their own is offered the Provider plan, below their plan's card. Whether it
  // is offered is read from what the server said of the account (components/ProviderPlanOffer.jsx).
  const providerOffer = providerPlanOffered({ user, me, ownOnly, nativeShell }) ? (
    <ProviderPlanOffer
      plan={plans.find((p) => p.tier_code === PROVIDER_PLAN) || null}
      plansUnread={plansUnread}
      nativeShell={nativeShell}
      storeBilling={storeBilling}
      checkoutOpen={checkoutOpen(me)}
      heldForReview={awaitingReview(user)}
      busyAction={busyAction}
      onPay={launchCheckout}
      offline={checkoutOffline}
    />
  ) : null;
  // Their read failed, so nothing is known about their account: the error alone, not the barn-management layout.
  if (!me && !managesBilling && !isHorseOwner) {
    return (
      <div data-testid="subscription-billing-page" className="pb-20 lg:pb-8">
        <PageHeader eyebrow="Membership" title="My Membership" subtitle="Your own EquineSync plan." action={refreshButton} />
        <Card hover={false} className="mb-6 border-equine-clay/40" data-testid="subscription-load-error">
          <div className="flex items-start gap-3 text-equine-clay">
            <AlertTriangle className="w-4 h-4 mt-0.5" />
            <div className="text-[15px]">{err || "Could not load your subscription."}</div>
          </div>
        </Card>
      </div>
    );
  }
  // What checkout would refuse, as the SERVER says it (routes/subscriptions.py, GET /subscriptions/me): the page keeps
  // no rule of its own. accountInForce: a paid Stripe plan is in force on the account shown. refusedTiers: the tiers a
  // press would be refused for, whichever account each bills (a manager's grid sells for the barn and for themselves).
  const accountInForce = Boolean(me?.stripe_plan_in_force);
  // The account's billing was not read (its read failed, on the page a manager or a horse owner sees): nothing below may be
  // shown as if it had been. The page said three things of such an account: usage at zero, an empty Change Plan
  // section, and that Manage in Stripe comes after a first checkout (the lead's review of R-1c, 17 Nov 2026).
  const nothingRead = me === null;
  // The words for the plan (R-1b, R-1c): its name in the catalog, never its code.
  // - "Free" is said only of what the page has READ: the account's billing was read, nothing paid is in force, and
  //   its row is the free tier's, or it has no row and its limits were read and are not a paid plan's (the two can
  //   disagree for a moment; the page then goes on naming the plan the limits are from).
  // - Behind the paywall an account read with nothing in force and no row has no plan YET, unless its limits were
  //   read as a paid plan's.
  // - Anything else with no name to show is "Your plan": a plan the catalog does not list, a plan list that was not
  //   read, limits that were not read, or a paid plan in force that the page was given no row for. ``planTier``
  //   falls back to "free" when nothing was read, so it is not what decides this: limits that were not read
  //   (``usage`` is null) say nothing about the account.
  const nothingInForce = me !== null && !accountInForce;
  const limitsRead = usage != null;
  const limitsFree = limitsRead && (usage.plan_tier_code || "free") === "free";
  const planName = planTier === "free" ? null : (currentPlan?.name || null);
  let planLabel = planName || NO_PLAN_NAME;
  if (nothingInForce && !sub && user?.payment_required === true && (limitsFree || !limitsRead)) planLabel = NO_PLAN_YET;
  else if (nothingInForce && (sub ? sub.plan_tier_code === "free" : limitsFree)) planLabel = FREE_PLAN_NAME;
  const refusedTiers = new Set(me?.plan_in_force_tiers || []);
  // The one sentence (lib/subscriptionBilling.js), with its support address made a link.
  const inForceNote = PLAN_IN_FORCE_NOTE.split(SUPPORT_EMAIL).flatMap((part, i) => (i
    ? [<a key={i} href={`mailto:${SUPPORT_EMAIL}`} className="text-equine-ink underline">{SUPPORT_EMAIL}</a>, part]
    : [part]));
  // 21g-a: the server marks the barn's billing view, for its management only, when the plan's buyer has deleted
  // their account (routes/subscriptions.py). The same link treatment as the sentence above.
  const buyerGoneNote = PLAN_BUYER_GONE_NOTE.split(SUPPORT_EMAIL).flatMap((part, i) => (i
    ? [<a key={i} href={`mailto:${SUPPORT_EMAIL}`} className="text-equine-ink underline">{SUPPORT_EMAIL}</a>, part]
    : [part]));
  // A person's own account with no plan to show, or, once their free period has ended unpaid, the plan they chose
  // offered again beside the free period's row (the lead on #2136, 20 Dec 2026: the server sends plan_awaiting_payment
  // with a row only then), so they have a plan to pay for.
  if (ownOnly && (!sub || me?.account?.plan_awaiting_payment)) {
    return (
      <div data-testid="subscription-billing-page" className="pb-20 lg:pb-8">
        <PageHeader eyebrow="Membership" title="My Membership" subtitle="Your own EquineSync plan." action={refreshButton} />
        {!online && <OnlineRequiredNote testId="subscription-online-required" className="mb-6" />}
        <FreePeriodNotice notice={me?.free_period_notice} />
        {err && (
          <Card hover={false} className="mb-6 border-equine-clay/40" data-testid="subscription-load-error">
            <div className="flex items-start gap-3 text-equine-clay">
              <AlertTriangle className="w-4 h-4 mt-0.5" />
              <div className="text-[15px]">{err}</div>
            </div>
          </Card>
        )}
        {/* #960: a plan of their own that ended owing is theirs to see and pay. The one plan offered on this view is
            the Provider plan, to a provider (#1618, below), so the fee line keeps "when you next choose a plan". */}
        <SubscriptionDebtCard
          debt={me.debt || null}
          loaded
          nativeShell={nativeShell}
          busy={busyAction === "reinstatement-fee"}
          offline={!online}
          returnedFromPayment={params.get("reinstatement") === "paid"}
          onPayFee={() => payReinstatementFee()}
          plansHere={false}
        />
        {accountInForce ? (
          // The account has lost its pointer to a plan that is in force and billed: say so, never "no plan".
          <Card hover={false} className="mb-6" data-testid="subscription-own-plan-in-force">
            <p className="text-[15px] text-equine-inkMuted max-w-2xl leading-relaxed" data-testid="subscription-plan-in-force-note">
              {inForceNote}
            </p>
          </Card>
        ) : (
        <OwnNoPlanCard
          account={me.account}
          plan={plans.find((p) => p.tier_code === me.account.plan_awaiting_payment)}
          plansUnread={plansUnread}
          barnName={user?.barn_name}
          nativeShell={nativeShell}
          restoring={busyAction === "restore"}
          onRestore={restoreFromStore}
          busyAction={busyAction}
          onPay={launchCheckout}
          offline={checkoutOffline}
        />
        )}
        {providerOffer}
      </div>
    );
  }
  // A manager's own plan, shown beside the barn's only when there is one and it is a different account. A barn owner
  // whose barn is their own workspace gets the same row from both reads: one plan, so one card.
  const ownIsAnotherAccount = ownMe?.account?.scope === "own" && ownMe.barn_id !== me?.barn_id;
  const ownPlan = ownIsAnotherAccount ? ownMe.subscription || null : null;
  // #960: what a manager's own ended plan still owes, shown and paid apart from the barn's.
  const ownDebt = ownIsAnotherAccount ? ownMe.debt || null : null;
  // Back from paying a fee: the return says which balance it was (scope "own" for a manager's own plan), so "paid"
  // is said on that card and never on the other one.
  const paidFee = params.get("reinstatement") === "paid" ? (params.get("scope") === "own" ? "own" : "barn") : null;
  // Gate 7: pilot/free and founder-managed (manual/comped) access is not a
  // Stripe subscription, so the Stripe portal is offered only for a paid one.
  const manualOrFreeSubscription = Boolean(
    sub &&
      (LOCAL_FREE_TIERS.has(planTier) ||
        ["manual", "comped"].includes(sub.billing_provider) ||
        sub.purchase_platform === "admin"),
  );
  // FD-2026-09-11-03: a subscription bought in the app is managed through the
  // store that sold it; the Stripe portal never applies to it. A web-bought
  // subscription seen inside the shell is managed outside the app.
  const storeSourced = Boolean(sub && STORE_PROVIDERS.has(sub.billing_provider));
  // A free period (free-period slice 2, R7): a comped plan with an end. Its end is current_period_end, which the grant
  // sets to it and the only end /subscriptions/me returns. It never renews; "Free until" is said only while the end is
  // ahead (nothing ends the row at its end). Display only: the row's cancel_at_period_end stays as stored.
  const freeEnd = sub?.billing_provider === "comped" && sub?.current_period_end ? sub.current_period_end : null;
  const freeUntil = freeEnd && new Date(freeEnd).getTime() > Date.now() ? freeEnd : null;
  const webSourcedInShell = nativeShell && Boolean(sub) && !storeSourced && !manualOrFreeSubscription;
  const canManageStripe = Boolean(sub && !manualOrFreeSubscription && !storeSourced);
  // A paid Stripe plan in force: checkout starts no second one (routes/subscriptions.py, PLAN_IN_FORCE), so nothing
  // on this page offers a Checkout the server would refuse: not a plan card, and not the Resume card.
  // The Resume buttons restart the tier shown, so they are refused exactly when that tier is.
  const resumeRefused = refusedTiers.has(planTier);
  // The plan shown is itself in force, Stripe-billed and behind on payment: its card says so, and how to pay.
  const pastDueInForce = resumeRefused && canManageStripe && sub?.status === "past_due";
  // The plans this person can start a Checkout for, and whether any is left out because of a plan in force.
  const sold = plans.filter((p) => p.tier_code !== "free");
  const openPlans = sold.filter((p) => !refusedTiers.has(p.tier_code));
  const someRefused = openPlans.length < sold.length;
  // Nothing a Checkout sells is left. The catalog also lists plans sold by contact and a free provider plan, which no
  // plan in force refuses; alone they are not a grid to choose from, so the note stands where the grid was.
  const noneLeft = someRefused && !openPlans.some((p) => SUBSCRIBABLE_TIERS.has(p.tier_code));
  const manualAccessNote = (
    <div
      data-testid="subscription-manual-access-note"
      className="text-sm text-equine-inkMuted text-right max-w-[220px] leading-relaxed"
    >
      <div className="text-equine-ink font-medium">Pilot/free access is managed by EquineSync.</div>
      <div>Pilot/free access is founder-managed and does not require Stripe payment setup.</div>
      <div>Paid plan changes use Stripe Checkout when enabled.</div>
    </div>
  );
  // The status pill is the plan row's status in words. With no row there is no status to show: the heading already
  // says Free, No plan yet or Your plan, and a bare "free" beside any of them says nothing true (R-1c).
  const status = sub?.status || null;
  const isResumable = sub && RESUMABLE_STATUSES.has(sub.status);
  // #960: a barn that keeps its plan settles the old debt first; no plan button can stand in for that.
  const debt = me?.debt || null;
  const settleFirst = !nativeShell && Boolean(debt?.fee_only);
  const isTrialing = sub?.status === "trialing";
  const trialDays = isTrialing ? daysUntil(sub?.trial_end) : null;

  // One resume button per cycle the plan prices (monthly first).
  const resumeCycles = currentPlan ? planCycles(currentPlan) : ["monthly", "annual"];
  // Pending when none of the plan's priced cycles can be checked out (the same test each Resume button uses).
  // With the plan list unread there is nothing to judge billing setup by: say that, not "setup pending".
  const resumePending = isResumable && !plansUnread && SUBSCRIBABLE_TIERS.has(planTier)
    && !resumeCycles.some((c) => isPlanCheckoutable(currentPlan, c));
  const resumeUnread = Boolean(isResumable && plansUnread);
  // A checkout that expired unpaid never became a plan (the lead, 17 Nov 2026): the card it shares with plans that
  // ended says so, and offers a new checkout. Nothing of it is a membership, or is there to resume.
  const expiredCheckout = sub?.status === "incomplete_expired";
  // The per-cycle Checkout buttons, as the card shows them: the sentence promises a cycle to pick only when they are.
  const cycleButtons = !nativeShell && !storeSourced && !resumeRefused && SUBSCRIBABLE_TIERS.has(planTier)
    && !resumePending && !resumeUnread;

  return (
    <div data-testid="subscription-billing-page" className="pb-20 lg:pb-8">
      <PageHeader
        eyebrow="Membership"
        title="My Membership"
        subtitle="Manage your EquineSync plan, billing cycle, and usage. Barn invoices and trainer payments live on the separate Billing page."
        action={refreshButton}
      />
      {!online && <OnlineRequiredNote testId="subscription-online-required" className="mb-6" />}

      {me?.account?.plan_buyer_gone === true && (
        <p className="mb-6 text-[15px] text-equine-inkMuted max-w-2xl leading-relaxed" data-testid="subscription-plan-buyer-gone">
          {buyerGoneNote}
        </p>
      )}
      {(user?.payment_required === true || user?.free_period_read_only === true) && user?.barn_plan_required === true && (
        <p className="mb-6 text-[15px] text-equine-inkMuted" data-testid="subscription-barn-plan-note">
          This barn needs its own barn plan. Choose one below to keep using it.
        </p>
      )}
      {user?.payment_required === true && user?.barn_plan_required !== true && (
        <p className="mb-6 text-[15px] text-equine-inkMuted" data-testid="subscription-leave-note">
          Not ready to choose a plan? You can{" "}
          <Link to="/settings/your-data" className="underline">download your data or delete your account</Link>.
        </p>
      )}

      <FreePeriodNotice notice={me?.free_period_notice} />

      {err && (
        <Card hover={false} className="mb-6 border-equine-clay/40" data-testid="subscription-load-error">
          <div className="flex items-start gap-3 text-equine-clay">
            <AlertTriangle className="w-4 h-4 mt-0.5" />
            <div className="text-[15px]">{err}</div>
          </div>
        </Card>
      )}

      <BusinessReadinessPanel title="Plan Status" testid="subscription-business-readiness" />

      <SubscriptionDebtCard
        debt={debt}
        loaded={Boolean(me)}
        nativeShell={nativeShell}
        busy={busyAction === "reinstatement-fee"}
        offline={!online}
        returnedFromPayment={paidFee === "barn"}
        onPayFee={() => payReinstatementFee()}
        plansHere={!ownOnly}
        nothingElseOwed={!ownDebt && !ownMe?.unread}
        paidWords={ownIsAnotherAccount ? "The reinstatement fee on your barn's plan is paid." : undefined}
      />
      {/* Inside the app each card is the same one-line note, so one is enough when the barn's already shows. */}
      {(ownDebt || (ownIsAnotherAccount && paidFee === "own")) && !(nativeShell && debt) && (
        <div data-testid="subscription-own-debt">
          <SubscriptionDebtCard
            debt={ownDebt}
            loaded
            nativeShell={nativeShell}
            busy={busyAction === "reinstatement-fee:own"}
            offline={!online}
            returnedFromPayment={paidFee === "own"}
            onPayFee={() => payReinstatementFee("own")}
            title="Own Plan Balance"
            plansHere={false}
            nothingElseOwed={!debt}
            paidWords="The reinstatement fee on your own plan is paid."
          />
        </div>
      )}
      {/* The plan shown has ended while another plan is in force on the account: no Resume card (its buttons would be
          refused). A person reading only their own account has no plan section below to carry the note, and nobody
          has one while the plan list is unread, so it is said here; otherwise it is read where the plan grid is. */}
      {(ownOnly || plansUnread) && isResumable && resumeRefused && !pastDueInForce && (
        <p className="text-[15px] text-equine-inkMuted mb-6 max-w-2xl leading-relaxed" data-testid="subscription-plan-in-force-note">
          {inForceNote}
        </p>
      )}

      {/* RESUME CTA — primary placement when the subscription is canceled,
          past_due, unpaid, or incomplete_expired. Soft-warn, not blocking. */}
      {isResumable && (!resumeRefused || pastDueInForce) && (
        <Card
          hover={false}
          className="mb-6 border-equine-clay/40 bg-none bg-equine-clay/10"
          data-testid="subscription-resume-card"
        >
          <div className="flex items-start gap-4 flex-wrap">
            <div className="rounded-full bg-equine-clay/15 p-2 border border-equine-clay/30">
              <AlertTriangle className="w-4 h-4 text-equine-clay" />
            </div>
            <div className="flex-1 min-w-[220px]">
              <div className="font-display text-xl text-equine-ink mb-1">
                {pastDueInForce ? "Your subscription payment is past due."
                  : expiredCheckout ? "Your Checkout Expired" : "Resume Your Membership"}
              </div>
              {expiredCheckout ? (
                <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-resume-words">
                  {planName
                    ? <>Your checkout for the <span className="font-medium">{planName}</span> plan expired</>
                    : <>Your checkout expired</>}
                  {" "}before it was paid, so no plan started.
                  {/* Inside the app this page starts no Checkout, so nothing is promised there (the note beside
                      the sentence is the app's own). */}
                  {nativeShell ? ""
                    : resumeUnread
                    ? " The options to start a new checkout could not be loaded. Refresh to try again."
                    : !cycleButtons ? ""
                    : ownOnly
                      ? " Pick a cycle to start a new checkout for the same plan."
                      : " Pick a cycle to start a new checkout for the same plan, or choose another plan below."}
                </p>
              ) : (
              <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-resume-words">
                {planName ? <>Your <span className="font-medium">{planName}</span> plan is{" "}</> : <>Your plan is{" "}</>}
                <span className="font-medium">{STATUS_LABEL[sub.status] || sub.status}</span>.
                {pastDueInForce
                  // Past due is still in force: a Checkout for it would be a second plan, which the server refuses.
                  // The way to pay is the payment method on the plan it has. The button is named only where this
                  // page shows it: not inside the native app, which shows its own note below instead.
                  ? (canManageStripe && !nativeShell
                    ? " Update your payment method in Manage in Stripe on this page. A new checkout cannot be started while this plan is in force."
                    : " A new checkout cannot be started while this plan is in force.")
                  : resumeUnread
                  ? " The options to restart it could not be loaded. Refresh to try again."
                  : ownOnly
                    ? " Pick a cycle to restart the same plan."
                    : " Pick a cycle below to restart with the same tier — or change plans anytime."}
              </p>
              )}
              {/* Terms 4.8 (#1594): the cycle buttons beside this start a Checkout for a plan that renews, and a
                  person who sees only their own plan has no plan list (and none of its words) on the page. Said
                  here, before the buttons, exactly where the buttons are. Each button names its own cycle. */}
              {cycleButtons && <PurchaseTerms here id={resumeTermsId} testid="subscription-resume-terms"
                className="text-sm text-equine-inkMuted leading-relaxed mt-2" linkClassName="underline text-equine-ink" />}
            </div>
            <div className="flex flex-wrap gap-2">
              {nativeShell && webSourcedInShell && (
                <div data-testid="subscription-native-billing-note" className="text-sm text-equine-inkMuted">
                  {NATIVE_BILLING_NOTE}
                </div>
              )}
              {nativeShell && !webSourcedInShell && SUBSCRIBABLE_TIERS.has(planTier) && (
                <button
                  onClick={() => launchStorePurchase(planTier)}
                  disabled={busyAction.startsWith("store:")}
                  data-testid={`subscription-store-resume-${planTier}`}
                  className="px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed transition-colors inline-flex items-center gap-1.5"
                >
                  {busyAction === `store:${planTier}` ? "Opening…" : "Resume in the App"} <ArrowRight className="w-3.5 h-3.5" />
                </button>
              )}
              {!nativeShell && storeSourced && (
                <div data-testid="subscription-store-managed-resume-note" className="text-sm text-equine-inkMuted max-w-[260px]">
                  {storeManagedNote(sub?.manage_through)}
                </div>
              )}
              {cycleButtons && (
                <>
                  {resumeCycles.map((c, i) => {
                    const ok = isPlanCheckoutable(currentPlan, c);
                    return (
                      <button
                        key={c}
                        onClick={() => launchCheckout(planTier, c)}
                        disabled={busyAction.startsWith("checkout:") || !ok || settleFirst || checkoutOffline}
                        data-testid={`subscription-resume-${planTier}-${c}`}
                        // #1754: a cycle that can start a Checkout is described by the renewal words. One that
                        // cannot keeps its title, which says why, as its description.
                        aria-describedby={ok ? resumeTermsId : undefined}
                        className={
                          i === 0
                            ? "px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed transition-colors inline-flex items-center gap-1.5"
                            : "px-4 py-2 rounded-full text-sm tracking-wide font-medium border border-equine-lavenderDeep/50 text-equine-ink hover:bg-equine-lavenderSoft/15 disabled:opacity-50 disabled:cursor-not-allowed transition-colors inline-flex items-center gap-1.5"
                        }
                        title={!ok ? `${CYCLE_TITLE[c]} cycle is unavailable for this plan`
                          : expiredCheckout ? `Start a new checkout on the ${CYCLE_SENTENCE[c]} cycle` : `Resume on the ${CYCLE_SENTENCE[c]} cycle`}
                      >
                        {expiredCheckout ? "Start" : "Resume"} {CYCLE_BUTTON[c]} {i === 0 && <ArrowRight className="w-3.5 h-3.5" />}
                      </button>
                    );
                  })}
                </>
              )}
              {!nativeShell && !storeSourced && !resumeRefused && resumePending && (
                <div
                  data-testid="subscription-resume-billing-setup-pending"
                  className="text-sm text-equine-ink bg-equine-amber/10 border border-equine-amber/30 rounded-full px-4 py-2 inline-flex items-center gap-1.5"
                >
                  <AlertTriangle className="w-3.5 h-3.5" /> Billing setup pending — contact support to {expiredCheckout ? "start your plan" : "resume"}
                </div>
              )}
            </div>
          </div>
        </Card>
      )}

      {/* STATUS CARD */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5 mb-10" data-testid="subscription-status-card">
        <Card className="lg:col-span-2">
          <div className="flex items-start justify-between gap-4 flex-wrap mb-5">
            <div>
              <div className="label-eyebrow mb-2">Current Plan</div>
              <div className="font-display text-3xl text-equine-ink" data-testid="subscription-plan-tier">
                {planLabel}
              </div>
              {freeUntil && (
                <div className="mt-1 text-sm text-equine-ink" data-testid="subscription-free-until">
                  Free until {fmtUtc(freeUntil)}
                </div>
              )}
              <div className="mt-2 flex items-center gap-2 flex-wrap">
                {status && (
                  <span data-testid="subscription-status-pill">
                    <StatusPill tone={STATUS_TONE[status] || "neutral"} dot>
                      {STATUS_LABEL[status] || status}
                    </StatusPill>
                  </span>
                )}
                {sub?.billing_cycle && (
                  <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted">
                    {CYCLE_TITLE[sub.billing_cycle] || sub.billing_cycle} cycle
                  </span>
                )}
              </div>
            </div>
            <div className="flex flex-col items-end gap-2">
              {nativeShell ? (
                storeSourced ? (
                  <button
                    onClick={manageInStore}
                    disabled={busyAction === "store-manage"}
                    data-testid="subscription-store-manage-btn"
                    className="inline-flex items-center gap-1.5 text-sm tracking-wide px-4 py-2 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                  >
                    {busyAction === "store-manage" ? "Opening…" : "Manage Subscription"}
                  </button>
                ) : webSourcedInShell ? (
                  <div
                    data-testid="subscription-native-portal-note"
                    className="text-sm text-equine-inkMuted text-right max-w-[220px] leading-relaxed"
                  >
                    {NATIVE_BILLING_NOTE}
                  </div>
                ) : manualOrFreeSubscription ? (
                  manualAccessNote
                ) : nothingRead || accountInForce ? null : (
                  // Left out where it is known that no plan is below to choose: an account whose billing was not read
                  // (the section is left out), and beside a plan in force (the section shows the app's note). It is
                  // still shown, older, where the plan list was not read or this build sells no plan in the app.
                  <div className="text-sm text-equine-inkMuted text-right max-w-[180px]">
                    Choose a plan below to subscribe in the app.
                  </div>
                )
              ) : canManageStripe ? (
                <button
                  onClick={() => openPortal()}
                  disabled={busyAction === "portal"}
                  data-testid="subscription-manage-stripe-btn"
                  className="inline-flex items-center gap-1.5 text-sm tracking-wide px-4 py-2 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                  title="Manage in Stripe"
                >
                  {busyAction === "portal" ? "Opening…" : "Manage in Stripe"}{" "}
                  <ExternalLink className="w-3.5 h-3.5" />
                </button>
              ) : storeSourced ? (
                <div
                  data-testid="subscription-store-managed-note"
                  className="text-sm text-equine-inkMuted text-right max-w-[240px] leading-relaxed"
                >
                  {storeManagedNote(sub?.manage_through)}
                </div>
              ) : manualOrFreeSubscription ? (
                manualAccessNote
              ) : nothingRead || accountInForce ? null : (
                // Shown only to an account read as having no plan row and nothing in force: not to one whose billing
                // was not read, nor beside a plan in force the page was given no row for. (An account whose plan has
                // ended reads the same way, so "first" is loose for it.)
                <div className="text-sm text-equine-inkMuted text-right max-w-[180px]">
                  Available after your first subscription checkout.
                </div>
              )}
              {nativeShell && (
                <button
                  onClick={restoreFromStore}
                  disabled={busyAction === "restore"}
                  data-testid="subscription-store-restore-btn"
                  className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted hover:text-equine-ink transition-colors disabled:opacity-40"
                >
                  {busyAction === "restore" ? "Restoring…" : "Restore Purchases"}
                </button>
              )}
            </div>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-3 gap-5 text-sm border-t border-equine-hairline pt-5">
            <Detail label="Period start" value={fmtDate(sub?.current_period_start)} testid="sub-period-start" />
            <Detail label="Period end"   value={fmtDate(sub?.current_period_end)}   testid="sub-period-end" />
            {isTrialing ? (
              <Detail
                label="Trial ends"
                value={trialDays != null ? `${fmtDate(sub.trial_end)} · ${trialDays}d left` : "—"}
                testid="sub-trial-end"
                icon={CalendarClock}
              />
            ) : (
              <Detail
                label="Auto-renew"
                value={
                  freeEnd
                    ? "No"
                    : sub?.cancel_at_period_end === true
                    ? `Off · ends ${fmtDate(sub.cancel_at || sub.current_period_end)}`
                    : sub?.cancel_at_period_end === false
                      ? "On"
                      : "—"
                }
                testid="sub-auto-renew"
              />
            )}
          </div>
        </Card>

        {/* Quick facts card */}
        {!ownOnly && <Card className="bg-equine-card">
          <div className="label-eyebrow mb-3">Why This Matters</div>
          <ul className="space-y-3 text-sm text-equine-inkMuted leading-relaxed">
            <li className="flex items-start gap-2">
              <CheckCircle2 className="w-3.5 h-3.5 mt-0.5 text-equine-lavenderDeep flex-shrink-0" />
              <span>Limits below are <span className="text-equine-ink font-medium">soft</span> — going over never blocks horse or user creation.</span>
            </li>
            <li className="flex items-start gap-2">
              <CheckCircle2 className="w-3.5 h-3.5 mt-0.5 text-equine-lavenderDeep flex-shrink-0" />
              <span>
                {nativeShell
                  ? "Plans bought in the app renew, change, and cancel through your device's subscription settings."
                  : "Cancellation, card updates, and invoice history live in Stripe's portal for paid plans."}{" "}
                Pilot and invited accounts are founder-managed and free during the pilot.
              </span>
            </li>
            <li className="flex items-start gap-2">
              <CheckCircle2 className="w-3.5 h-3.5 mt-0.5 text-equine-lavenderDeep flex-shrink-0" />
              <span>Barn invoices, physical payment tracking, and trainer charges are tracked separately on the <Link to="/billing" className="underline text-equine-ink">Billing</Link> page.</span>
            </li>
          </ul>
        </Card>}
      </div>

      {providerOffer}

      {ownPlan && (
        <OwnPlanCard
          plan={ownPlan}
          planName={plans.find((p) => p.tier_code === ownPlan.plan_tier_code)?.name}
          nativeShell={nativeShell}
          busy={busyAction === "portal:own"}
          onManage={() => openPortal("own")}
        />
      )}

      {!ownOnly && (<>
      {/* USAGE METERS: left out when usage could not be read, so no meter shows a zero that was never counted. */}
      {!usageUnread && !nothingRead && (<>
      <SectionEyebrow>Usage · Soft Limits</SectionEyebrow>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-5 mb-12" data-testid="subscription-usage-grid">
        <UsageMeter
          label="Horses"
          used={usage?.usage?.horses?.used ?? 0}
          limit={usage?.usage?.horses?.limit}
          testid="usage-horses"
        />
        <UsageMeter
          label="Users"
          used={usage?.usage?.users?.used ?? 0}
          limit={usage?.usage?.users?.limit}
          testid="usage-users"
        />
        <UsageMeter
          label="Storage (GB)"
          used={usage?.usage?.storage_gb?.used ?? 0}
          limit={usage?.usage?.storage_gb?.limit}
          testid="usage-storage"
        />
      </div>
      </>)}

      {/* G1 A15 (V5F-097): the add-on catalog, read-only. */}
      <AddOnCatalogCard className="mb-12" />

      {/* Where Choose a Plan goes (PR F): every form this choice takes, the store's plans in the app included. */}
      <div data-testid="subscription-plan-choice">
      {/* CHANGE PLAN — inside the native shell the priced tiers are bought
          through store billing; a web-bought subscription shows a neutral
          note there, and a store-bought one shows the store note on the web.
          Left out when the plan list could not be read: there is nothing to choose from. Left out too when the
          account's billing was not read: what it may choose is not known. */}
      {plansUnread || nothingRead ? null : nativeShell ? (
        // A Stripe plan in force on the account shown is a web-bought plan even when the account has lost its pointer
        // to it: the app's note, never a store purchase beside it (CodeRabbit, 15 Nov 2026).
        webSourcedInShell || accountInForce ? (
          <p className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed" data-testid="subscription-native-plan-note">
            {NATIVE_BILLING_NOTE}
          </p>
        ) : !storeBilling ? (
          <p className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed" data-testid="subscription-store-unavailable-note">
            {STORE_BILLING_UNAVAILABLE_NOTE}
          </p>
        ) : (
          <>
            <SectionEyebrow>Choose a Plan</SectionEyebrow>
            <p className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed">
              Pick a plan to see the billing options offered for it. Plans renew through your device&apos;s subscription settings.
            </p>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5" data-testid="subscription-store-plan-grid">
              {plans
                .filter((p) => SUBSCRIBABLE_TIERS.has(p.tier_code))
                .filter((p) => !refusedTiers.has(p.tier_code))
                .map((plan) => (
                  <PlanPickerCard
                    key={plan.tier_code}
                    plan={plan}
                    currentTier={planTier}
                    currentCycle={sub?.billing_cycle}
                    onCheckout={launchCheckout}
                    busyAction={busyAction}
                    storeMode
                  />
                ))}
            </div>
          </>
        )
      ) : storeSourced ? (
        <p className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed" data-testid="subscription-store-managed-plan-note">
          {storeManagedNote(sub?.manage_through)}
        </p>
      ) : noneLeft ? (
        // Lead, 14 Nov 2026: with a paid plan in force a second Checkout would bill both, so none is offered and
        // the server refuses one. True of today's code only: how a plan change should work is with the founder.
        <>
        <SectionEyebrow>Change Plan</SectionEyebrow>
        <p className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed" data-testid="subscription-plan-in-force-note">
          {inForceNote}
        </p>
        </>
      ) : (
      <>
      <SectionEyebrow>Change Plan</SectionEyebrow>
      {someRefused && accountInForce && (
        // Some plans are left out: the account they bill already has a plan in force. The rest can still be bought
        // (a manager's own plans beside the barn's, or the barn's beside their own). The sentence is about the
        // account this page shows, so it is said only when that is the one with the plan; a manager whose OWN
        // plan is the one in force reads that plan in its own card, and their own tiers are simply not offered.
        <p className="text-[15px] text-equine-inkMuted mb-3 max-w-2xl leading-relaxed" data-testid="subscription-plan-in-force-note">
          {inForceNote}
        </p>
      )}
      <p className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed">
        Choosing a plan starts a Stripe Checkout. Six-month and annual cycles use the
        catalog price. Invited owner access stays separate from self-paid individual-owner memberships.
      </p>
      {/* Terms 4.8 (#1594): said above the cards, before a plan is chosen. Each card has its own cycles. Only where
          a card can start a Checkout: a plan sold by contract, or one with no cycle on sale, is not bought here. */}
      {openPlans.some((plan) => isPlanCheckoutable(plan)) && <PurchaseTerms here testid="subscription-plan-grid-terms"
        className="text-[15px] text-equine-inkMuted mb-5 max-w-2xl leading-relaxed" linkClassName="underline text-equine-ink" />}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5" data-testid="subscription-plan-grid">
        {openPlans
          .map((plan) => (
            <PlanPickerCard
              key={plan.tier_code}
              plan={plan}
              currentTier={planTier}
              currentCycle={sub?.billing_cycle}
              onCheckout={launchCheckout}
              busyAction={busyAction}
              settleFirst={settleFirst}
              offline={checkoutOffline}
            />
          ))}
      </div>
      </>
      )}
      </div>
      </>)}
    </div>
  );
}

// =============================================================================
// Sub-components
// =============================================================================

// A person with no plan of their own. Three cases, and each sentence has to be true of the person reading it.
// Inside the app, Restore Purchases stays reachable here: a plan bought in the store may not have reached us yet.
// A plan chosen at sign-up and never paid for gets the way to pay for it (lead, 13 Nov 2026: before this the card said
// "not active yet" and offered nothing). On the web it is Stripe Checkout, one button per cycle the plan can be bought
// on, each saying what that Checkout does today. Inside the app it is the store's own sheet, which states its price
// and any trial itself, so the card claims neither.
function OwnNoPlanCard({ account, plan, plansUnread, barnName, nativeShell, restoring, onRestore, busyAction, onPay,
  offline = false }) {
  // #1754: each cycle's button is described by its words: today's charge, then the renewal and the way to cancel.
  const describedBy = useId();
  const awaiting = account?.plan_awaiting_payment;
  const planName = plan?.name;
  const trialDays = account?.awaiting_trial_days;
  // With the plan list unread there is no price or cycle to show: one button, and Checkout states the amount.
  const cycles = plan ? checkoutableCycles(plan) : (plansUnread ? ["monthly"] : []);
  const payWords = (cycle) => {
    const price = plan ? priceCentsForCycle(plan, cycle) : null;
    const amount = price != null ? `${formatCents(price)} ${CYCLE_SUFFIX[cycle]}` : null;
    // The prices shown are before tax; when Checkout will add it, that is said (as the balance card says it).
    const tax = account?.awaiting_tax_at_checkout ? " Any tax is added at checkout." : "";
    if (trialDays > 0) return `${trialDays}-day free trial${amount ? `, then ${amount}` : ""}. You are not charged today.${tax}`;
    if (trialDays === 0) return `${amount ? `You are charged ${formatCents(price)} today, then ${amount}.` : "You are charged today."}${tax}`;
    return "Checkout shows what you pay today before you confirm.";
  };
  return (
    <Card hover={false} className="mb-10 max-w-2xl" data-testid="subscription-own-no-plan">
      <div className="label-eyebrow mb-2">Your Plan</div>
      {awaiting ? (
        <>
          <div className="font-display text-2xl text-equine-ink" data-testid="subscription-own-awaiting-payment">
            {planName || "Your plan"} is not active yet
          </div>
          <p className="mt-2 text-[15px] text-equine-inkMuted leading-relaxed">
            You chose this plan when you signed up. It has not been paid for, so it is not active.
          </p>
          {account?.awaiting_review ? (
            // Checkout refuses an account awaiting review or rejected, so no button is offered, on the web or in
            // the app: a trial would run and a card be charged for a product the account cannot open.
            <p className="mt-3 text-sm text-equine-inkMuted" data-testid="subscription-own-pay-after-review">
              You can pay for this plan once your account has been approved.
            </p>
          ) : nativeShell ? (
            <button
              onClick={() => onPay(awaiting, "monthly")}
              disabled={Boolean(busyAction)}
              data-testid="subscription-own-pay-store-btn"
              className="mt-4 px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-2"
            >
              {busyAction === `store:${awaiting}` ? "Opening…" : `Choose ${planName || "This Plan"}`} <ArrowRight className="w-3.5 h-3.5" />
            </button>
          ) : cycles.length > 0 ? (
            <div className="mt-4 space-y-3" data-testid="subscription-own-pay">
              {cycles.map((cycle) => {
                const busy = busyAction === `checkout:${awaiting}:${cycle}`;
                return (
                  <div key={cycle} className="flex flex-wrap items-center gap-x-4 gap-y-2">
                    <button
                      onClick={() => onPay(awaiting, cycle, trialDays)}
                      disabled={Boolean(busyAction) || offline}
                      data-testid={`subscription-own-pay-btn-${cycle}`}
                      aria-describedby={`${describedBy}-words-${cycle} ${describedBy}-terms-${cycle}`}
                      className="px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-2"
                    >
                      {busy ? "Opening…" : `Continue to ${CYCLE_BUTTON[cycle]} Payment`} <ArrowRight className="w-3.5 h-3.5" />
                    </button>
                    <span id={`${describedBy}-words-${cycle}`} className="text-sm text-equine-inkMuted" data-testid={`subscription-own-pay-words-${cycle}`}>
                      {payWords(cycle)}
                    </span>
                    {/* Terms 4.8 (#1594): beside each button, before it is pressed. */}
                    <PurchaseTerms cycle={cycle} here id={`${describedBy}-terms-${cycle}`} testid={`subscription-own-pay-terms-${cycle}`}
                      className="basis-full text-sm text-equine-inkMuted leading-relaxed" linkClassName="underline text-equine-ink" />
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="mt-3 text-sm text-equine-inkMuted" data-testid="subscription-own-pay-unavailable">
              This plan can&apos;t be paid for online yet. Contact EquineSync support and we&apos;ll set it up.
            </p>
          )}
        </>
      ) : (
        <>
          <div className="font-display text-2xl text-equine-ink">No plan of your own</div>
          <p className="mt-2 text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-own-no-plan-words">
            {account?.in_barn
              ? `You don't have a plan of your own. Your access here comes from ${barnName || "your barn"}.`
              : "You don't have a plan of your own."}
          </p>
        </>
      )}
      {nativeShell && (
        <button
          onClick={onRestore}
          // One store operation at a time: a restore that finished first would clear the busy state and let the
          // purchase be started twice while its sheet is still open (CodeRabbit, #1463).
          disabled={restoring || Boolean(busyAction)}
          data-testid="subscription-store-restore-btn"
          className="mt-4 text-sm uppercase tracking-[0.06em] text-equine-inkMuted hover:text-equine-ink transition-colors disabled:opacity-40"
        >
          {restoring ? "Restoring…" : "Restore Purchases"}
        </button>
      )}
    </Card>
  );
}

// A manager's own plan, beside the barn's. It is managed in Stripe on its own (scope "own").
function OwnPlanCard({ plan, planName, nativeShell, busy, onManage }) {
  const managedElsewhere = STORE_PROVIDERS.has(plan.billing_provider);
  const founderManaged = LOCAL_FREE_TIERS.has(plan.plan_tier_code)
    || ["manual", "comped"].includes(plan.billing_provider) || plan.purchase_platform === "admin";
  return (
    <Card hover={false} className="mb-10" data-testid="subscription-own-plan-card">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <div className="label-eyebrow mb-2">Your Own Plan</div>
          <div className="font-display text-2xl text-equine-ink" data-testid="subscription-own-plan-tier">
            {planName || NO_PLAN_NAME}
          </div>
          <div className="mt-2 flex items-center gap-2 flex-wrap">
            {plan.status && (
              <span data-testid="subscription-own-plan-status">
                <StatusPill tone={STATUS_TONE[plan.status] || "neutral"}>{STATUS_LABEL[plan.status] || plan.status}</StatusPill>
              </span>
            )}
            <span className="text-sm text-equine-inkMuted">Separate from the barn&apos;s plan above. It bills you, not the barn.</span>
          </div>
        </div>
        {nativeShell ? (
          <div className="text-sm text-equine-inkMuted text-right max-w-[220px] leading-relaxed" data-testid="subscription-own-plan-native-note">
            {managedElsewhere ? storeManagedNote(plan.manage_through) : NATIVE_BILLING_NOTE}
          </div>
        ) : managedElsewhere ? (
          <div className="text-sm text-equine-inkMuted text-right max-w-[240px] leading-relaxed" data-testid="subscription-own-plan-store-note">
            {storeManagedNote(plan.manage_through)}
          </div>
        ) : founderManaged ? null : (
          <button
            onClick={onManage}
            disabled={busy}
            data-testid="subscription-own-plan-manage-btn"
            className="inline-flex items-center gap-1.5 text-sm tracking-wide px-4 py-2 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            {busy ? "Opening…" : "Manage in Stripe"} <ExternalLink className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    </Card>
  );
}

function Detail({ label, value, testid, icon: Icon }) {
  return (
    <div data-testid={testid}>
      <div className="label-eyebrow mb-1.5 flex items-center gap-1.5">
        {Icon && <Icon strokeWidth={1.5} className="w-3 h-3 text-equine-inkMuted" />}
        {label}
      </div>
      <div className="text-equine-ink text-[15px]">{value}</div>
    </div>
  );
}

function UsageMeter({ label, used, limit, testid }) {
  const hasLimit = limit != null && Number.isFinite(limit) && limit > 0;
  const pct = hasLimit ? Math.min(1, used / limit) : 0;
  // Color tones — all approved palette tokens. Sage = healthy, amber = soft
  // warning at ≥80%, clay = at/over limit. NO new tokens introduced.
  let toneBar = "bg-equine-sage";
  let tonePill = "info";
  let toneCopy = null;
  if (hasLimit) {
    if (used >= limit) {
      toneBar = "bg-equine-clay";
      tonePill = "critical";
      toneCopy = "Over plan limit — upgrade for more headroom.";
    } else if (pct >= 0.8) {
      toneBar = "bg-equine-amber";
      tonePill = "warning";
      toneCopy = "Approaching plan limit.";
    } else {
      toneBar = "bg-equine-lavenderSoft";
      tonePill = "info";
    }
  } else {
    toneBar = "bg-equine-lavenderSoft";
  }

  const limitDisplay = hasLimit ? `${used} / ${limit}` : `${used} / unlimited`;
  return (
    <Card data-testid={testid}>
      <div className="flex items-start justify-between mb-3">
        <div className="label-eyebrow">{label}</div>
        <StatusPill tone={tonePill} dot>{hasLimit ? `${Math.round(pct * 100)}%` : "Unlimited"}</StatusPill>
      </div>
      <div className="font-display text-3xl text-equine-ink leading-none" data-testid={`${testid}-count`}>
        {limitDisplay}
      </div>
      <div className="mt-4 h-1.5 rounded-full bg-equine-soft overflow-hidden">
        <div
          className={`h-full ${toneBar} transition-all`}
          style={{ width: hasLimit ? `${Math.round(pct * 100)}%` : "100%" }}
          data-testid={`${testid}-bar`}
        />
      </div>
      {toneCopy && (
        <div className="mt-3 text-sm text-equine-inkMuted leading-relaxed" data-testid={`${testid}-warn`}>
          {toneCopy}
        </div>
      )}
    </Card>
  );
}

function PlanPickerCard({ plan, currentTier, currentCycle, onCheckout, busyAction, storeMode = false, settleFirst = false,
  offline = false }) {
  // Phase 15.C — auto-snap the toggle to whichever cycle is actually
  // checkoutable so the user never lands on a disabled CTA by default. Falls
  // back to "monthly" for contact-sales plans (where the toggle is hidden).
  const initialCycle = storeMode ? "monthly" : firstAvailableCycle(plan) || "monthly";
  const [cycle, setCycle] = useState(initialCycle);
  // The cycles this card offers: on the web every cycle the plan prices
  // (monthly, six-month where D-14 gave the tier one, annual); in the shell
  // the cycles the stores sell for it (Elite Barn: monthly only).
  const cardCycles = storeMode ? storeCycles(plan) : planCycles(plan);
  const isCurrent = plan.tier_code === currentTier;
  const isCurrentCycle = isCurrent && currentCycle === cycle;
  const contactSales = !!plan.contact_sales;
  // storeMode (FD-2026-09-11-03): the store sells the tier; Stripe price ids
  // do not gate the call to action, and the paywall carries the store's cycles.
  const checkoutKey = storeMode ? `store:${plan.tier_code}` : `checkout:${plan.tier_code}:${cycle}`;
  const busy = busyAction === checkoutKey;
  const checkoutable = storeMode || isPlanCheckoutable(plan, cycle);
  const noCyclesAvailable = !storeMode && !contactSales && !isPlanCheckoutable(plan);

  const handleClick = () => {
    if (contactSales) {
      window.location.assign(CONTACT_SALES_MAILTO);
      return;
    }
    if (!checkoutable) return; // safety — CTA is disabled in this state
    onCheckout(plan.tier_code, cycle);
  };

  const ctaCopy = contactSales
    ? "Contact Sales"
    : settleFirst
    ? "Settle Your Balance First"
    : storeMode
    ? (isCurrent ? "Current Plan" : busy ? "Opening…" : `Choose ${plan.name || "This Plan"}`)
    : noCyclesAvailable
    ? "Billing Setup Pending"
    : !checkoutable
    ? `${CYCLE_BUTTON[cycle]} Unavailable`
    : isCurrentCycle
    ? "Current Plan"
    : isCurrent
    ? `Switch to ${CYCLE_BUTTON[cycle]}`
    : busy
    ? "Opening…"
    : `Switch to ${plan.name || "This Plan"}`;

  const ctaDisabled = storeMode
    ? (busy || isCurrent)
    : (busy || isCurrentCycle || (!contactSales && (settleFirst || !checkoutable || offline)));

  return (
    <Card
      hover={!isCurrent}
      className={isCurrent ? "border-equine-lavenderDeep/50" : ""}
      data-testid={`plan-card-${plan.tier_code}`}
    >
      <div className="flex items-start justify-between gap-2 mb-3">
        <div>
          <div className="font-display text-2xl text-equine-ink">{plan.name || "Plan"}</div>
        </div>
        {isCurrent && (
          <StatusPill tone="saddle" dot>Current</StatusPill>
        )}
      </div>

      {!contactSales && (storeMode || isPlanCheckoutable(plan)) && cardCycles.length > 1 && (
        <div className="inline-flex bg-equine-soft rounded-full p-0.5 mb-4" data-testid={`plan-cycle-toggle-${plan.tier_code}`}>
          {cardCycles.map((c) => {
            const savings = cycleSavingsPct(plan, c);
            return (
              <button
                key={c}
                type="button"
                onClick={() => setCycle(c)}
                disabled={!storeMode && !isPlanCheckoutable(plan, c)}
                className={`px-3 py-1.5 text-sm tracking-wide rounded-full transition-colors inline-flex items-center gap-1.5 ${
                  cycle === c
                    ? "bg-equine-surface text-equine-ink shadow-sm"
                    : "text-equine-inkMuted hover:text-equine-ink disabled:opacity-40"
                }`}
                data-testid={`plan-cycle-${c}-${plan.tier_code}`}
              >
                {CYCLE_LABEL[c]}
                {savings != null && (
                  <span className="text-sm tracking-[0.06em] uppercase text-equine-ink font-medium" data-testid={`plan-savings-${c}-${plan.tier_code}`}>
                    Save {savings}%
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      <div className="mb-4">
        {contactSales ? (
          <div className="font-display text-3xl text-equine-ink">Let&apos;s talk</div>
        ) : (
          <div className="font-display text-3xl text-equine-ink">
            {formatCents(priceCentsForCycle(plan, cycle))}
            <span className="text-sm text-equine-inkMuted font-sans ml-1">{CYCLE_SUFFIX[cycle]}</span>
          </div>
        )}
        {plan.description && (
          <p className="mt-2 text-sm text-equine-inkMuted leading-relaxed">{plan.description}</p>
        )}
      </div>

      {plan.feature_limits && (
        <ul className="space-y-1.5 mb-5 text-sm text-equine-inkMuted">
          {plan.feature_limits.horses != null && (
            <li className="flex items-center gap-2">
              <Sparkles className="w-3 h-3 text-equine-lavenderDeep" />
              Up to <span className="text-equine-ink">{plan.feature_limits.horses}</span> horses
            </li>
          )}
          {plan.feature_limits.users != null && (
            <li className="flex items-center gap-2">
              <Sparkles className="w-3 h-3 text-equine-lavenderDeep" />
              Up to <span className="text-equine-ink">{plan.feature_limits.users}</span> users
            </li>
          )}
          {plan.feature_limits.storage_gb != null && (
            <li className="flex items-center gap-2">
              <Sparkles className="w-3 h-3 text-equine-lavenderDeep" />
              <span className="text-equine-ink">{plan.feature_limits.storage_gb} GB</span> storage
            </li>
          )}
        </ul>
      )}

      <button
        onClick={handleClick}
        disabled={ctaDisabled}
        data-testid={`plan-cta-${plan.tier_code}`}
        className={`w-full text-sm tracking-wide font-medium py-2.5 rounded-full transition-colors inline-flex items-center justify-center gap-1.5 ${
          isCurrentCycle
            ? "bg-equine-soft text-equine-inkMuted cursor-default"
            : isCurrent || contactSales
            ? "border border-equine-lavenderDeep/50 text-equine-ink hover:bg-equine-lavenderSoft/15 disabled:opacity-60 disabled:cursor-not-allowed"
            : "bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-60 disabled:cursor-not-allowed"
        }`}
      >
        {ctaCopy} {!isCurrentCycle && checkoutable && !contactSales && <ArrowRight className="w-3.5 h-3.5" />}
      </button>
      {noCyclesAvailable && (
        <div
          data-testid={`plan-billing-setup-pending-${plan.tier_code}`}
          className="mt-2 text-sm text-equine-clay leading-snug"
        >
          Stripe pricing for this plan is being configured. Contact support to subscribe.
        </div>
      )}
    </Card>
  );
}
