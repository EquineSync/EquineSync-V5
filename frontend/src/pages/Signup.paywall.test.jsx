// Lead's ruling, 10 Nov 2026: "free" is never a self-serve horse owner's choice. The sign-up page records the owner
// plan even when a link names the free one, and the plan step offers no free card.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
let mockNativeShell = false;
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNativeShell }));

const PLANS = [
  { tier_code: "free", name: "Invited Horse Owner Portal", monthly_price_cents: 0 },
  { tier_code: "individual_owner", name: "Individual Owner", monthly_price_cents: 1500, stripe_provisioned: true },
];

beforeEach(() => {
  mockNativeShell = false;
  api.get.mockImplementation(async (url) => ({ data: url === "/billing/plans" ? PLANS : [] }));
  api.post.mockImplementation(async (url, body) => ({ data: { token: "t", refresh_token: "r", user: { id: "u", role: body.role } } }));
});

const toPlanStep = async (path) => {
  render(<MemoryRouter initialEntries={[path]}><Signup /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Lovelace" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  fireEvent.change(await screen.findByTestId("signup-profile-horse_name"), { target: { value: "Hay" } });
  fireEvent.change(screen.getByTestId("signup-profile-horse_relationship"), { target: { value: "owner" } });
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/signup", expect.anything()));
  return api.post.mock.calls.find(([url]) => url === "/auth/signup")[1];
};

test("a link naming the free plan still creates a horse owner on the owner plan", async () => {
  const payload = await toPlanStep("/signup?role=horse_owner&tier=free");
  expect(payload.tier).toBe("individual_owner");
});

// Independent review, 14 Nov 2026: the checkout-in-flight refusals send {code, message}. The page rendered the
// detail as a child, and React throws on an object.
test.each([
  ["a coded refusal", { code: "checkout_being_confirmed", message: "Your checkout is being confirmed." }, "Your checkout is being confirmed."],
  ["a sentence", "This plan is not available.", "This plan is not available."],
  ["a detail with no words", { code: "something" }, "Could not start checkout."],
])("a refused checkout at sign-up shows its words: %s", async (_name, detail, words) => {
  // A plan that can be bought online, so the plan step's button is live.
  api.get.mockImplementation(async (url) => ({ data: url === "/billing/plans" ? PLANS.map((plan) => ({ ...plan, has_monthly: true })) : [] }));
  await toPlanStep("/signup?role=horse_owner");
  api.post.mockImplementation(async (url) => {
    if (url === "/subscriptions/checkout") throw { response: { status: 409, data: { detail } } };
    return { data: {} };
  });
  fireEvent.click(await screen.findByTestId("signup-tier-individual_owner"));
  await waitFor(() => expect(screen.getByTestId("signup-start-trial")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("signup-start-trial"));
  await waitFor(() => expect(screen.getByTestId("signup-error")).toHaveTextContent(words));
  expect(api.post).toHaveBeenCalledWith("/subscriptions/checkout", expect.objectContaining({ plan_tier_code: "individual_owner" }));
});

test("the plan step offers a horse owner no free card", async () => {
  await toPlanStep("/signup?role=horse_owner");
  expect(await screen.findByTestId("signup-tier-individual_owner")).toBeInTheDocument();
  expect(screen.queryByTestId("signup-tier-free")).toBeNull();
});

// Founder's 21m: payment before access for barn owners and trainers. The server says so on the account sign-up just
// made (payment_required); the plan step then offers that role's own paid plans and says a card is asked for.
const ALL_PLANS = [
  { tier_code: "free", name: "Invited Horse Owner Portal", monthly_price_cents: 0 },
  { tier_code: "service_provider_free", name: "Provider invited access", monthly_price_cents: 0 },
  { tier_code: "individual_owner", name: "Individual Owner", monthly_price_cents: 1499 },
  { tier_code: "trainer_no_lesson", name: "Trainer", monthly_price_cents: 5999 },
  { tier_code: "trainer_lesson_15", name: "Trainer 15", monthly_price_cents: 9999 },
  { tier_code: "starter_barn", name: "Starter Barn", monthly_price_cents: 6999 },
  { tier_code: "elite_barn", name: "Elite Barn", monthly_price_cents: 29999 },
  { tier_code: "enterprise", name: "Enterprise", monthly_price_cents: 0, contact_sales: true },
];
const shownTiers = () => screen.getAllByTestId(/^signup-tier-/).map((card) => card.getAttribute("data-testid").replace("signup-tier-", ""));

const toPlanStepAs = async (role, fields, { paymentRequired }) => {
  api.get.mockImplementation(async (url) => ({ data: url === "/billing/plans" ? ALL_PLANS : [] }));
  api.post.mockImplementation(async (url, body) => ({
    data: { token: "t", refresh_token: "r", user: { id: "u", role: body.role, payment_required: paymentRequired } } }));
  render(<MemoryRouter initialEntries={[`/signup?role=${role}`]}><Signup /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Lovelace" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await screen.findByTestId("signup-step-profile");
  for (const [field, value] of Object.entries(fields)) {
    // true: a box to tick (a facility's services); anything else: a value to type or choose.
    if (value === true) fireEvent.click(screen.getByTestId(field));
    else fireEvent.change(screen.getByTestId(`signup-profile-${field}`), { target: { value } });
  }
  fireEvent.click(screen.getByTestId("signup-accept-terms"));
  fireEvent.click(screen.getByTestId("signup-accept-privacy"));
  fireEvent.click(screen.getByTestId("signup-step-next"));
  await screen.findByTestId("signup-step-membership");
  await waitFor(() => expect(screen.queryByTestId("signup-plan-empty")).toBeNull());
  return api.post.mock.calls.find(([url]) => url === "/auth/signup")[1];
};
const TRAINER_FIELDS = { display_name: "Ada Training", facility_affiliation: "Independent", service_area: "Lexington, KY", role_type: "independent" };
const BARN_FIELDS = { facility_name: "Oak Hill", facility_address: "1 Barn Lane, Lexington, KY", "signup-facility-service-boarding": true };

test("a trainer the server asks to pay first is offered the trainer plans only, and told a card is asked for", async () => {
  const payload = await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: true });
  expect(payload.tier).toBe("trainer_no_lesson");
  expect(shownTiers()).toEqual(["trainer_no_lesson", "trainer_lesson_15"]);
  expect(screen.getByTestId("signup-card-before-access")).toHaveTextContent(
    "You will be asked for a card at checkout before you can use EquineSync. It is not charged until the 14-day trial ends.");
  expect(screen.queryByTestId("signup-finish-free")).toBeNull();
});

test("a barn owner the server asks to pay first is offered the barn plans and the custom contract", async () => {
  const payload = await toPlanStepAs("barn_owner", BARN_FIELDS, { paymentRequired: true });
  expect(payload.tier).toBe("starter_barn");
  expect(shownTiers()).toEqual(["starter_barn", "elite_barn", "enterprise"]);
  expect(screen.getByTestId("signup-card-before-access")).toBeInTheDocument();
});

test("a trainer the server lets in sees the plan step as before", async () => {
  await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: false });
  expect(shownTiers().sort()).toEqual(ALL_PLANS.map((plan) => plan.tier_code).sort());
  expect(screen.queryByTestId("signup-card-before-access")).toBeNull();
});

test("inside the native app, where the store sells the plan, nothing is said about a card or its trial", async () => {
  mockNativeShell = true;
  await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: true });
  expect(shownTiers()).toEqual(["trainer_no_lesson", "trainer_lesson_15"]);
  expect(screen.queryByTestId("signup-card-before-access")).toBeNull();
});

test("a horse owner who must pay first is told the same about the card", async () => {
  await toPlanStepAs("horse_owner", { horse_name: "Hay", horse_relationship: "owner" }, { paymentRequired: true });
  expect(screen.getByTestId("signup-card-before-access")).toBeInTheDocument();
  expect(screen.queryByTestId("signup-tier-free")).toBeNull();
});

test("a custom contract is arranged by contact, so nothing is said about a card or a trial for it", async () => {
  await toPlanStepAs("barn_owner", BARN_FIELDS, { paymentRequired: true });
  expect(screen.getByTestId("signup-card-before-access")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("signup-tier-enterprise"));
  expect(screen.queryByTestId("signup-card-before-access")).toBeNull();
  fireEvent.click(screen.getByTestId("signup-tier-elite_barn"));
  expect(screen.getByTestId("signup-card-before-access")).toBeInTheDocument();
});

// Terms 4.8 (#1594, founder's L15, 19 Nov 2026): the sign-up page says the chosen plan renews and how to cancel,
// before the trial is started.
const RENEWS_MONTHLY = "This plan renews automatically every month until you cancel. "
  + "Cancel any time with Manage in Stripe on the Subscription page. How cancelling works";

test("a paid plan chosen at sign-up says that it renews and how to cancel", async () => {
  await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: true });
  expect(screen.getByTestId("signup-purchase-terms").textContent).toBe(RENEWS_MONTHLY);
  expect(screen.getByRole("link", { name: "How cancelling works" })).toHaveAttribute("href", "/terms#payments");
  // #1754: the words are above the plan list, far from the button; the button is described by them.
  expect(screen.getByTestId("signup-start-trial")).toHaveAccessibleDescription(RENEWS_MONTHLY);
});

test("inside the native app the store states its own terms, so sign-up adds none", async () => {
  mockNativeShell = true;
  await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: true });
  expect(screen.queryByTestId("signup-purchase-terms")).toBeNull();
});

test("a custom contract is not bought here, so nothing is said about it renewing", async () => {
  await toPlanStepAs("barn_owner", BARN_FIELDS, { paymentRequired: true });
  expect(screen.getByTestId("signup-purchase-terms").textContent).toBe(RENEWS_MONTHLY);
  fireEvent.click(screen.getByTestId("signup-tier-enterprise"));
  expect(screen.queryByTestId("signup-purchase-terms")).toBeNull();
});

// The mutant run of 28 Nov 2026: each of the two reasons a plan says nothing about renewing needs a plan the other
// reason does not also hide. The catalog's contract plan lists no price, so the test above cannot tell them apart.
test("a custom contract that lists a price is still not bought here, so nothing is said about it renewing", async () => {
  const enterprise = ALL_PLANS.find((plan) => plan.tier_code === "enterprise");
  const before = { ...enterprise };
  Object.assign(enterprise, { monthly_price_cents: 250000 });
  try {
    await toPlanStepAs("barn_owner", BARN_FIELDS, { paymentRequired: true });
    expect(screen.getByTestId("signup-purchase-terms")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("signup-tier-enterprise"));
    expect(screen.queryByTestId("signup-purchase-terms")).toBeNull();
  } finally {
    Object.keys(enterprise).forEach((key) => delete enterprise[key]);
    Object.assign(enterprise, before);
  }
});

test("a plan with no price is not bought, so nothing is said about it renewing", async () => {
  await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: false });
  fireEvent.click(screen.getByTestId("signup-tier-trainer_no_lesson"));
  expect(screen.getByTestId("signup-purchase-terms").textContent).toBe(RENEWS_MONTHLY);
  fireEvent.click(screen.getByTestId("signup-tier-free"));
  expect(screen.queryByTestId("signup-purchase-terms")).toBeNull();
});

// CodeRabbit on #1671: when the chosen cycle cannot be bought, the checkout bills the first cycle that can (and the
// page says so beside the button). The renewal words must name that same cycle, not the one that was picked.
test("the renewal words name the cycle the checkout will bill when the chosen cycle cannot be bought", async () => {
  const trainer = ALL_PLANS.find((plan) => plan.tier_code === "trainer_no_lesson");
  const before = { ...trainer };
  Object.assign(trainer, { has_monthly: false, has_annual: true, annual_price_cents: 59900 });
  try {
    await toPlanStepAs("trainer", TRAINER_FIELDS, { paymentRequired: true });
    expect(screen.getByTestId("signup-cycle-fallback-hint")).toHaveTextContent("annual cycle instead");
    expect(screen.getByTestId("signup-purchase-terms")).toHaveTextContent(
      "This plan renews automatically every year until you cancel.");
    api.post.mockImplementation(async () => ({ data: {} }));
    fireEvent.click(screen.getByTestId("signup-start-trial"));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/subscriptions/checkout",
      expect.objectContaining({ plan_tier_code: "trainer_no_lesson", billing_cycle: "annual" })));
  } finally {
    Object.keys(trainer).forEach((key) => delete trainer[key]);
    Object.assign(trainer, before);
  }
});
