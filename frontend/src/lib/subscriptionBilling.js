// Phase 15.C — shared helpers for the Subscription Billing UI. Pure
// front-end utilities; no network calls. Source data: GET /api/billing/plans
// (see backend/routes/subscriptions.py::list_plans).

// Display order — mirrors backend PLAN_CATALOG in core/billing_provisioning.py.
// "free" is the Invited Client/local finalize tier; public paid tiers
// use Stripe Checkout; custom-contract plans route to Contact Sales.
export const PLAN_ORDER = [
  "free",
  "individual_owner",
  "service_provider_free",
  "service_provider_premium",
  "private_owner_plus",
  "starter_barn",
  "advanced_barn",
  "elite_barn",
  "trainer_no_lesson",
  "trainer_lesson_15",
  "trainer_lesson_50",
  "enterprise",
  "community_program",
];

export const SUBSCRIBABLE_TIERS = new Set([
  "individual_owner",
  "service_provider_premium",
  "private_owner_plus",
  "starter_barn",
  "advanced_barn",
  "elite_barn",
  "trainer_no_lesson",
  "trainer_lesson_15",
  "trainer_lesson_50",
]);

export const sortPlans = (plans) => {
  const idx = (t) => {
    const i = PLAN_ORDER.indexOf(t);
    return i === -1 ? 999 : i;
  };
  return [...(plans || [])].sort((a, b) => idx(a.tier_code) - idx(b.tier_code));
};

// Convert cents → "$1,499" / "$149.99" string. Strips trailing .00.
export const formatCents = (cents) => {
  if (cents == null) return "—";
  const dollars = cents / 100;
  const hasFraction = Math.round(dollars) !== dollars;
  return `$${dollars.toLocaleString(undefined, {
    minimumFractionDigits: hasFraction ? 2 : 0,
    maximumFractionDigits: 2,
  })}`;
};

// Billing cycles — mirrors backend BILLING_CYCLES in core/billing_provisioning.py.
// Monthly and annual are priced on every paid tier; six-month exists only on
// the tiers whose annual price exceeds Apple's $1,000 subscription ceiling
// (D-14, 14 Sep 2026: Advanced Barn, Trainer + Lesson Program 50), sold at the
// same price on the web and in the stores. A plan prices a cycle when
// `<cycle>_price_cents` is non-null; `has_<cycle>` says a Stripe Price is wired.
export const BILLING_CYCLES = ["monthly", "six_month", "annual"];
export const CYCLE_MONTHS = { monthly: 1, six_month: 6, annual: 12 };
export const CYCLE_LABEL = { monthly: "Monthly", six_month: "6 months", annual: "Annual" };
// Sentence-start form: "Six-month cycle", "Annual unavailable".
export const CYCLE_TITLE = { monthly: "Monthly", six_month: "Six-month", annual: "Annual" };
// Short suffix after a price: "$149.99 / mo", "$749.99 / 6 mo", "$1,499 / yr".
export const CYCLE_SUFFIX = { monthly: "/ mo", six_month: "/ 6 mo", annual: "/ yr" };
export const CYCLE_SENTENCE = { monthly: "monthly", six_month: "six-month", annual: "annual" };
// In a button's label: "Switch to Six-Month", "Continue to Monthly Payment".
export const CYCLE_BUTTON = { monthly: "Monthly", six_month: "Six-Month", annual: "Annual" };

export const priceCentsForCycle = (plan, cycle) => {
  const v = plan?.[`${cycle}_price_cents`];
  return v == null ? null : v;
};

// Whether the catalog prices this cycle for the plan at all (independent of
// whether Stripe is wired — see isPlanCheckoutable for that).
export const planOffersCycle = (plan, cycle) =>
  BILLING_CYCLES.includes(cycle) && priceCentsForCycle(plan, cycle) != null;

// The cycles a plan prices, in catalog order.
export const planCycles = (plan) => BILLING_CYCLES.filter((c) => planOffersCycle(plan, c));

// The cycles the stores sell for a plan (from /api/billing/plans
// `store_billing_cycles`; D-14 narrows it for three tiers). Falls back to the
// priced cycles when the field is absent.
export const storeCycles = (plan) => {
  const list = Array.isArray(plan?.store_billing_cycles) ? plan.store_billing_cycles : null;
  return list && list.length ? BILLING_CYCLES.filter((c) => list.includes(c)) : planCycles(plan);
};

// The cycles any plan in a catalog prices — what a page-level toggle offers.
export const availableCycles = (plans) =>
  BILLING_CYCLES.filter((c) => (plans || []).some((p) => !p?.contact_sales && planOffersCycle(p, c)));

// The cycle a card shows when the page-level toggle picks one the plan does
// not price: fall back to monthly (every paid plan prices it).
export const effectiveCycle = (plan, cycle) => (planOffersCycle(plan, cycle) ? cycle : "monthly");

// Savings of a longer cycle against paying monthly for the same months:
// rounded whole percent, or null when the cycle is monthly, unpriced, or
// not actually a discount.
export const cycleSavingsPct = (plan, cycle) => {
  const m = plan?.monthly_price_cents;
  const total = priceCentsForCycle(plan, cycle);
  const months = CYCLE_MONTHS[cycle];
  if (!months || months === 1 || m == null || total == null || m <= 0 || total <= 0) return null;
  const full = m * months;
  if (total >= full) return null;
  const pct = Math.round(((full - total) / full) * 100);
  // A price-point rounding (Service Provider Premium annual $179.99 against
  // 12 x $15.00) is not a discount worth a badge.
  return pct > 0 ? pct : null;
};

// Annual-vs-monthly savings: rounded whole percent. Returns null when one of
// the prices is missing or the annual price isn't actually a discount.
export const annualSavingsPct = (plan) => cycleSavingsPct(plan, "annual");

// Friendly label for a subscription status returned by /api/subscriptions/me.
export const STATUS_LABEL = {
  trialing: "Free trial",
  active: "Active",
  past_due: "Payment past due",
  unpaid: "Unpaid",
  canceled: "Canceled",
  incomplete: "Awaiting first payment",
  incomplete_expired: "Checkout expired",
  paused: "Paused",
};

// `StatusPill` tone for each status using approved brand/status tokens only.
export const STATUS_TONE = {
  trialing: "info",
  active: "success",
  past_due: "warning",
  unpaid: "warning",
  canceled: "critical",
  incomplete: "warning",
  incomplete_expired: "critical",
  paused: "neutral",
};

// What the page says where the plan grid was, while a paid Stripe plan is in force. ONE sentence, the same one the
// server answers a refused checkout with (routes/subscriptions.py, PLAN_IN_FORCE): a backend test holds the two
// equal, so it is changed in both or the suite fails. It says only what is true of today's code (lead, 14 Nov 2026):
// whether Stripe's portal offers a change of plan is a Dashboard setting nobody has confirmed, so a change of plan
// goes to support. When that setting is confirmed, this sentence and the server's change together.
// It names this page by its title (My Membership; "the Billing page" is /billing), and stays true where no Manage in
// Stripe button is shown (the native app; an account that lost its pointer to the plan).
export const PLAN_IN_FORCE_NOTE = "This account already has a plan, so a second one cannot be started here. To cancel it, use Manage in Stripe on the My Membership page. If that button is not shown, or to change to a different plan, contact support@equine-sync.com.";
// What the page calls a plan with no name to show: the plan list was not read, or no longer lists the plan. A plan
// is shown by its name in the catalog and never by its stored code ("starter_barn"), which is not for a customer to
// read (promotion 78 rehearsal, R-1 and R-1b, 16 Nov 2026).
export const NO_PLAN_NAME = "Your plan";
// What the page calls having no plan. "Free" only for an account the page has READ as having no plan and nothing in
// force; an account like that which must pay before it has access has no plan yet, which "Free" would misstate
// (lead's review of #1546, 16 Nov 2026).
export const FREE_PLAN_NAME = "Free";
export const NO_PLAN_YET = "No plan yet";
// The address in it, so the page can make it a link without a second copy of the sentence.
export const SUPPORT_EMAIL = "support@equine-sync.com";
// Custom plans are asked for at the same address.
export const CONTACT_SALES_MAILTO = `mailto:${SUPPORT_EMAIL}?subject=EquineSync%20custom%20plan%20enquiry`;
// 21g-a (lead's words, 15 Nov 2026): said to a barn's management when the person who bought the barn's plan has
// deleted their account. True whatever the Stripe portal allows: it changes to the Manage in Stripe wording only
// once the lead has confirmed the portal's setting with the founder. The one constant for it.
export const PLAN_BUYER_GONE_NOTE = "The person who set up this plan no longer has an account. Contact support to move the plan to a card of your own: support@equine-sync.com.";

// Statuses where the user should see a "Resume membership" CTA. Mirrors the
// 15.B webhook lifecycle states that take a barn off paid access.
export const RESUMABLE_STATUSES = new Set([
  "canceled",
  "past_due",
  "incomplete_expired",
  "unpaid",
]);

// Days remaining until an ISO timestamp; never negative. Returns null if the
// timestamp is missing or unparseable.
export const daysUntil = (iso) => {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return null;
  return Math.max(0, Math.ceil((t - Date.now()) / 86_400_000));
};

// Phase 15.C — Stripe price-ID readiness gate. `/api/billing/plans` returns
// `has_monthly` / `has_six_month` / `has_annual` based on the presence of a
// Stripe Price ID for the cycle on the backend. When false, `/api/subscriptions/
// checkout` raises HTTP 500 ("missing a Stripe Price for cycle=…"). The UI
// must disable any CTA that would otherwise hit that 500 and surface a
// "Billing Setup Pending" message instead. Contact-sales plans
// are always considered un-checkoutable here — those use mailto. With no
// cycle given: whether any cycle is checkoutable.
export const isPlanCheckoutable = (plan, cycle) => {
  if (!plan || plan.contact_sales) return false;
  if (BILLING_CYCLES.includes(cycle)) return !!plan[`has_${cycle}`];
  return BILLING_CYCLES.some((c) => !!plan[`has_${c}`]);
};

// The checkoutable cycles for a plan, in catalog order.
export const checkoutableCycles = (plan) => BILLING_CYCLES.filter((c) => isPlanCheckoutable(plan, c));

// Returns the first available cycle for a plan, or null if none.
export const firstAvailableCycle = (plan) => checkoutableCycles(plan)[0] || null;
