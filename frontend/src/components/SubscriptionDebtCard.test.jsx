import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "../pages/SubscriptionBilling";
import { api } from "../lib/api";

let mockUser;
let mockNative;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("./AddOnCatalogCard", () => () => null);
jest.mock("./BusinessReadinessPanel", () => () => null);
jest.mock("../lib/nativeShell", () => ({
  isNativeShell: () => mockNative,
  storeManagedNote: () => "Store managed",
  NATIVE_BALANCE_NOTE: "Your account has a balance to settle.",
}));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(["apple"]), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(), waitForStoreSubscription: jest.fn() }));

const PLANS = [{ tier_code: "starter_barn", name: "Starter", monthly_price_cents: 9900, has_monthly: true },
  { tier_code: "advanced_barn", name: "Advanced", monthly_price_cents: 19900, has_monthly: true }];
const LIVE = { plan_tier_code: "starter_barn", status: "active", billing_provider: "stripe", billing_cycle: "monthly" };

const answer = (debt, subscription = LIVE) => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
    : path === "/subscriptions/me" ? { subscription, ...(debt ? { debt } : {}) }
      : { plan_tier_code: "starter_barn", usage: {}, limits: {} } }));
};
const view = (entry = "/billing/subscription") => render(<MemoryRouter initialEntries={[entry]}><SubscriptionBilling /></MemoryRouter>);

beforeEach(() => {
  jest.clearAllMocks();
  mockNative = false;
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
});

test("a barn keeping its plan pays the fee on a button that says so, and no plan button stands in for it", async () => {
  const location = window.location;
  delete window.location;
  window.location = { ...location, origin: "http://localhost", assign: jest.fn() };
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true });
  api.post.mockResolvedValue({ data: { url: "https://provider.invalid/fee" } });
  try {
    view();
    const pay = await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" });
    expect(screen.queryByRole("button", { name: /Switch to/ })).not.toBeInTheDocument();
    for (const button of screen.getAllByRole("button", { name: "Settle your balance first" })) expect(button).toBeDisabled();
    await userEvent.click(pay);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][0]).toBe("/subscriptions/reinstatement-fee/checkout");
    await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://provider.invalid/fee"));
  } finally {
    window.location = location;
  }
});

test("what is left of an undercharged fee is the amount on the button", async () => {
  answer({ fee_cents: 2500, fee_next_cents: 2500, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByRole("button", { name: "Pay the $25 reinstatement fee" })).toBeEnabled();
});

test("two ended plans: the button is what this payment covers, and what remains is said", async () => {
  answer({ fee_cents: 10000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" })).toBeEnabled();
  expect(screen.getByTestId("subscription-debt-fee-remaining")).toHaveTextContent("Another $50 in fees remains after it");
});

test("an amount Stripe couldn't confirm isn't stated: the button names the fee and the page says checkout shows it", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, fee_confirmed: false, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByRole("button", { name: "Pay the reinstatement fee" })).toBeEnabled();
  const card = screen.getByTestId("subscription-debt-card");
  expect(card).toHaveTextContent("The exact amount shows at checkout");
  expect(card.textContent).not.toMatch(/\$/);
});

test("with no plan and an unconfirmed amount, the plan buttons' fee isn't stated either", async () => {
  answer({ fee_cents: 10000, fee_next_cents: 5000, fee_confirmed: false, balance_cents: 0, invoice_urls: [], fee_only: false }, null);
  view();
  expect(await screen.findByTestId("subscription-debt-fee-on-plan")).toHaveTextContent("The exact amount shows at checkout");
  expect(screen.getByTestId("subscription-debt-card").textContent).not.toMatch(/\$/);
  expect(screen.queryByTestId("subscription-debt-fee-remaining")).not.toBeInTheDocument();
});

test("with tax added at checkout, the page says the amount is before it", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, fee_confirmed: true, tax_at_checkout: true, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByTestId("subscription-debt-fee")).toHaveTextContent("Any tax is added at checkout.");
});

test("a fee billed on an invoice has no fee button, only that invoice to pay", async () => {
  answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 17000, invoice_urls: ["https://invoice.invalid/fee"], fee_only: true });
  view();
  expect(await screen.findByRole("link", { name: "Pay invoice" })).toHaveAttribute("href", "https://invoice.invalid/fee");
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
});

test("a barn with a store plan pays on the web, beside the store's own note", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true }, { ...LIVE, billing_provider: "apple" });
  view();
  expect(await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" })).toBeEnabled();
  expect(screen.getByTestId("subscription-store-managed-plan-note")).toBeInTheDocument();
});

test("with no plan, the fee is named before the plan buttons that carry it, and they still work", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: false }, null);
  view();
  expect(await screen.findByTestId("subscription-debt-fee-on-plan")).toHaveTextContent("A $50 reinstatement fee is added when you choose a plan");
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Settle your balance first" })).not.toBeInTheDocument();
});

test("an unpaid invoice shows what is owed and a link to pay it", async () => {
  answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 12000, invoice_urls: ["https://invoice.invalid/1"], fee_only: true });
  view();
  expect(await screen.findByTestId("subscription-debt-balance")).toHaveTextContent("$120 in unpaid invoices is still owed");
  expect(screen.getByRole("link", { name: "Pay invoice" })).toHaveAttribute("href", "https://invoice.invalid/1");
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
});

test("inside the native shell it is one line of text, with no link, price or button", async () => {
  mockNative = true;
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 12000, invoice_urls: ["https://invoice.invalid/1"], fee_only: true });
  view();
  const card = await screen.findByTestId("subscription-debt-card");
  expect(card).toHaveTextContent("Your account has a balance to settle.");
  expect(card.textContent).not.toMatch(/\$/);
  expect(card.querySelector("a, button")).toBeNull();
});

test("the shell's note names no route to paying: store rules bar pointing at another payment method", () => {
  const { NATIVE_BALANCE_NOTE } = jest.requireActual("../lib/nativeShell");
  expect(NATIVE_BALANCE_NOTE).toBe("Your account has a balance to settle.");
  expect(NATIVE_BALANCE_NOTE).not.toMatch(/web|online|site|portal|browser|email|pay|link|\$/i);
});

test("inside the native shell a barn that owes nothing sees no card", async () => {
  mockNative = true;
  answer(null);
  view();
  await screen.findByTestId("subscription-billing-page");
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("subscription-debt-card")).not.toBeInTheDocument();
});

describe("after paying the fee", () => {
  const PAID = "/billing/subscription?reinstatement=paid";

  test("nothing left: says so", async () => {
    answer(null);
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-settled")).toHaveTextContent("Your reinstatement fee is paid. Nothing more is owed.");
  });

  test("a balance that failed to load never says nothing is owed", async () => {
    api.get.mockRejectedValue({ response: { data: { detail: "down" } } });
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-unread")).toHaveTextContent("couldn't read your balance");
    expect(screen.queryByTestId("subscription-debt-settled")).not.toBeInTheDocument();
  });

  test("paid, with the webhook still to land: says the fee is paid and offers no second payment", async () => {
    answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 0, invoice_urls: [], fee_only: true });
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-fee-paid")).toHaveTextContent("Your reinstatement fee is paid.");
    expect(screen.getByTestId("subscription-debt-finishing")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
  });

  test("an invoice left: says the fee is paid and what is still owed", async () => {
    answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 12000, invoice_urls: [], fee_only: true });
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-fee-paid")).toHaveTextContent("Your reinstatement fee is paid.");
    expect(screen.getByTestId("subscription-debt-balance")).toHaveTextContent("$120");
  });
});

// #960, lead 13 Nov 2026: a personal plan can end owing like any other, so whoever owes sees it and can pay it.
describe("a plan of the person's own that ended owing", () => {
  const OWN = { scope: "own", in_barn: true, plan_awaiting_payment: null };
  const FEE_ONLY = { fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true };
  const answerOwn = ({ mine, own }) => {
    api.get.mockImplementation((path, config) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
      : path === "/subscriptions/me" ? (config?.params?.scope === "own" ? own : mine)
        : { plan_tier_code: "starter_barn", usage: {}, limits: {} } }));
  };
  const withAssign = async (run) => {
    const location = window.location;
    delete window.location;
    window.location = { ...location, origin: "http://localhost", assign: jest.fn() };
    api.post.mockResolvedValue({ data: { url: "https://provider.invalid/fee" } });
    try { await run(); } finally { window.location = location; }
  };

  test("a trainer with no plan now sees the unpaid invoice and its link, above the no-plan card", async () => {
    mockUser = { id: "t1", barn_id: "barn-a", role: "trainer", minor_status: "adult" };
    answerOwn({ mine: { barn_id: "acct_owner_t1", subscription: null, account: OWN,
      debt: { fee_cents: 5000, fee_next_cents: 5000, balance_cents: 5999, invoice_urls: ["https://invoice.invalid/1"], fee_only: false } } });
    view();
    expect(await screen.findByTestId("subscription-debt-balance")).toHaveTextContent("$59.99 in unpaid invoices is still owed.");
    expect(screen.getByTestId("subscription-pay-invoice-0")).toHaveAttribute("href", "https://invoice.invalid/1");
    // No plan is offered on this view, so the fee line promises no button below.
    expect(screen.getByTestId("subscription-debt-fee-on-plan")).toHaveTextContent("A $50 reinstatement fee is added when you next choose a plan.");
    expect(screen.getByTestId("subscription-own-no-plan")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
  });

  test("a trainer with a live plan of their own pays the fee, and the request names no barn or scope", async () => {
    mockUser = { id: "t1", barn_id: "barn-a", role: "trainer", minor_status: "adult" };
    answerOwn({ mine: { barn_id: "acct_owner_t1", subscription: { ...LIVE, plan_tier_code: "trainer_no_lesson" }, account: OWN, debt: FEE_ONLY } });
    await withAssign(async () => {
      view();
      await userEvent.click(await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" }));
      expect(api.post).toHaveBeenCalledWith("/subscriptions/reinstatement-fee/checkout", { origin_url: "http://localhost" }, expect.anything());
      await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://provider.invalid/fee"));
    });
  });

  test("a trainer who owes nothing sees no balance card", async () => {
    mockUser = { id: "t1", barn_id: "barn-a", role: "trainer", minor_status: "adult" };
    answerOwn({ mine: { barn_id: "acct_owner_t1", subscription: null, account: OWN } });
    view();
    expect(await screen.findByTestId("subscription-own-no-plan")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-debt-card")).not.toBeInTheDocument();
  });

  test("a manager sees their own plan's balance apart from the barn's, and its button pays their own", async () => {
    answerOwn({ mine: { barn_id: "barn-a", subscription: LIVE, account: { scope: "barn" } },
      own: { barn_id: "acct_owner_adult-a", subscription: { ...LIVE, plan_tier_code: "trainer_no_lesson" }, account: OWN, debt: FEE_ONLY } });
    await withAssign(async () => {
      view();
      const own = await screen.findByTestId("subscription-own-debt");
      expect(within(own).getByTestId("subscription-debt-title")).toHaveTextContent("Balance on your own previous plan");
      // The barn owes nothing, so the only balance card is their own.
      expect(screen.getAllByTestId("subscription-debt-card")).toHaveLength(1);
      await userEvent.click(within(own).getByRole("button", { name: "Pay the $50 reinstatement fee" }));
      expect(api.post).toHaveBeenCalledWith("/subscriptions/reinstatement-fee/checkout",
        { origin_url: "http://localhost", scope: "own" }, expect.anything());
    });
  });

  // Independent review, 13 Nov 2026: one return address served both fees, so "paid" always landed on the barn's card.
  describe("back from paying a fee, a manager with a plan of their own", () => {
    const BARN = { barn_id: "barn-a", subscription: LIVE, account: { scope: "barn" } };
    const THEIRS = { barn_id: "acct_owner_adult-a", subscription: { ...LIVE, plan_tier_code: "trainer_no_lesson" }, account: OWN };

    test("their own fee: it is said on their own balance, once", async () => {
      answerOwn({ mine: BARN, own: THEIRS });
      view("/billing/subscription?reinstatement=paid&scope=own");
      const own = await screen.findByTestId("subscription-own-debt");
      expect(within(own).getByTestId("subscription-debt-settled").textContent).toBe(" The reinstatement fee on your own plan is paid. Nothing more is owed.");
      expect(screen.getAllByTestId("subscription-debt-card")).toHaveLength(1);
    });

    test("their own fee, while the barn still has an unpaid invoice: the barn's card claims no fee was paid", async () => {
      answerOwn({ mine: { ...BARN, debt: { fee_cents: 0, fee_next_cents: 0, balance_cents: 9900, invoice_urls: ["https://invoice.invalid/9"], fee_only: true } },
        own: THEIRS });
      view("/billing/subscription?reinstatement=paid&scope=own");
      const own = await screen.findByTestId("subscription-own-debt");
      expect(within(own).getByTestId("subscription-debt-settled").textContent).toBe(" The reinstatement fee on your own plan is paid.");
      expect(screen.queryByTestId("subscription-debt-fee-paid")).not.toBeInTheDocument();
      expect(screen.getByTestId("subscription-debt-balance")).toHaveTextContent("$99 in unpaid invoices is still owed.");
    });

    test("the barn's fee, while their own plan still owes: paid is said on the barn's, without 'nothing more is owed'", async () => {
      answerOwn({ mine: BARN, own: { ...THEIRS, debt: FEE_ONLY } });
      view("/billing/subscription?reinstatement=paid");
      const own = await screen.findByTestId("subscription-own-debt");
      expect(within(own).getByRole("button", { name: "Pay the $50 reinstatement fee" })).toBeInTheDocument();
      expect(within(own).queryByTestId("subscription-debt-fee-paid")).not.toBeInTheDocument();
      const settled = screen.getByTestId("subscription-debt-settled");
      expect(own).not.toContainElement(settled);
      expect(settled.textContent).toBe(" The reinstatement fee on your barn's plan is paid.");
    });

    // Second review, 13 Nov 2026: the barn still owes its own FEE, and the confirmation stands on a card with no
    // title right under it. It has to say whose fee was paid, or the page reads "owed" and "paid" about one fee.
    test("their own fee, while the barn still owes a fee: the confirmation names their own plan", async () => {
      answerOwn({ mine: { ...BARN, debt: FEE_ONLY }, own: THEIRS });
      view("/billing/subscription?reinstatement=paid&scope=own");
      const own = await screen.findByTestId("subscription-own-debt");
      expect(within(own).getByTestId("subscription-debt-settled").textContent).toBe(" The reinstatement fee on your own plan is paid.");
      expect(screen.getByRole("button", { name: "Pay the $50 reinstatement fee" })).toBeInTheDocument();   // the barn's
      expect(own).not.toContainElement(screen.getByRole("button", { name: "Pay the $50 reinstatement fee" }));
    });

    // CodeRabbit, #960: a failed read of their own account is not "they owe nothing there".
    test("the barn's fee, when their own account could not be read: paid is said, 'nothing more is owed' is not", async () => {
      api.get.mockImplementation((path, config) => (path === "/subscriptions/me" && config?.params?.scope === "own"
        ? Promise.reject({ response: { status: 500 } })
        : Promise.resolve({ data: path === "/billing/plans" ? PLANS : path === "/subscriptions/me" ? BARN
          : { plan_tier_code: "starter_barn", usage: {}, limits: {} } })));
      view("/billing/subscription?reinstatement=paid");
      const settled = await screen.findByTestId("subscription-debt-settled");
      expect(settled.textContent).toBe(" Your reinstatement fee is paid.");
      expect(screen.queryByTestId("subscription-own-debt")).not.toBeInTheDocument();
    });

    test("with no return from payment and nothing owed on either, there is no balance card at all", async () => {
      answerOwn({ mine: BARN, own: THEIRS });
      view();
      await screen.findByTestId("subscription-status-card");
      expect(screen.queryByTestId("subscription-debt-card")).not.toBeInTheDocument();
    });
  });

  test("inside the app a manager who owes on both sees the one-line note once", async () => {
    mockNative = true;
    answerOwn({ mine: { barn_id: "barn-a", subscription: LIVE, account: { scope: "barn" }, debt: FEE_ONLY },
      own: { barn_id: "acct_owner_adult-a", subscription: LIVE, account: OWN, debt: FEE_ONLY } });
    view();
    await screen.findByTestId("subscription-debt-native-note");
    expect(screen.getAllByTestId("subscription-debt-native-note")).toHaveLength(1);
  });

  test("a barn owner whose barn is their own workspace sees one balance card, not the same balance twice", async () => {
    mockUser = { id: "adult-a", barn_id: "acct_owner_adult-a", role: "barn_owner", minor_status: "adult" };
    const same = { barn_id: "acct_owner_adult-a", subscription: LIVE, debt: FEE_ONLY };
    answerOwn({ mine: { ...same, account: { scope: "barn" } }, own: { ...same, account: OWN } });
    view();
    await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" });
    expect(screen.getAllByTestId("subscription-debt-card")).toHaveLength(1);
    expect(screen.queryByTestId("subscription-own-debt")).not.toBeInTheDocument();
  });
});

// #960 (lead's ruling, 18 Nov 2026): the fee was billed on an invoice this account is not shown (its Stripe customer
// is held by another account too). The card says what is true, in the server's words, and nothing it can't keep.
const REVIEW_WORDS = "This billing account needs a review before it can be managed online. Contact EquineSync support.";
const BILLED_ELSEWHERE = { fee_cents: 0, fee_next_cents: 0, balance_cents: 0, invoice_urls: [], fee_only: true,
  fee_billed_elsewhere: true, fee_billed_elsewhere_words: REVIEW_WORDS };

test("a fee billed on an invoice not shown here says to contact support, never that billing is finishing", async () => {
  answer(BILLED_ELSEWHERE);
  view();
  expect(await screen.findByTestId("subscription-debt-billed-elsewhere")).toHaveTextContent(REVIEW_WORDS);
  expect(screen.queryByTestId("subscription-debt-finishing")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-pay-invoice-0")).not.toBeInTheDocument();
});

test("a fee billed elsewhere beside an unpaid invoice of its own shows both, and says no fee was paid", async () => {
  answer({ ...BILLED_ELSEWHERE, balance_cents: 12000, invoice_urls: ["https://invoice.invalid/own"] });
  view("/billing/subscription?reinstatement=paid");
  expect(await screen.findByTestId("subscription-debt-billed-elsewhere")).toHaveTextContent(REVIEW_WORDS);
  expect(screen.getByTestId("subscription-debt-balance")).toHaveTextContent("$120");
  expect(screen.getByTestId("subscription-pay-invoice-0")).toHaveAttribute("href", "https://invoice.invalid/own");
  expect(screen.queryByTestId("subscription-debt-fee-paid")).not.toBeInTheDocument();
});

test("without the server's words the state shows nothing of its own making", async () => {
  answer({ ...BILLED_ELSEWHERE, fee_billed_elsewhere_words: undefined });
  view();
  await screen.findByTestId("subscription-debt-card");
  expect(screen.queryByTestId("subscription-debt-billed-elsewhere")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-debt-finishing")).not.toBeInTheDocument();
});
