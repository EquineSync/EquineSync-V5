// #1618: the plan links on a provider's locked cards share one read of GET /subscriptions/me. A link shows only while
// the web Checkout would open (`checkout_open`) and My Membership has something to choose: the Provider plan's offer, or
// the payment of a plan chosen at sign-up. An answer for an earlier person or barn is never used.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { ProviderCheckoutScope, ProviderPlanLink } from "./ProviderPlanOffer";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
let mockNative = false;
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => mockNative }));
// Whether this app build can sell through the store (a build without a store key cannot).
let mockStore = true;
jest.mock("../native/storeBilling", () => ({ ...jest.requireActual("../native/storeBilling"), storeBillingAvailable: () => mockStore }));
// The operation context: `live` says whether the page's person and barn are still the ones a read was made for;
// `lock` is the callback the page's context calls when they change.
let live = true;
let lock = null;
const mockContext = { capture: () => () => live, requestConfig: {}, user: { id: "p1", role: "veterinarian" } };
jest.mock("../hooks/useOperationalRecovery", () => ({
  useOperationalContext: (onLock) => { lock = onLock; return mockContext; },
}));

const OPEN = { checkout_open: true };
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const reads = () => api.get.mock.calls.filter(([url]) => url === "/subscriptions/me").length;
const show = () => render(
  <MemoryRouter>
    <ProviderCheckoutScope>
      <ProviderPlanLink testid="a-link" lead="Upgrade on My Membership to do the thing." />
      <ProviderPlanLink testid="b-link" />
    </ProviderCheckoutScope>
  </MemoryRouter>,
);

beforeEach(() => {
  jest.clearAllMocks();
  mockNative = false;
  mockStore = true;
  live = true;
  lock = null;
  mockContext.user = { id: "p1", role: "veterinarian" };
});

test("open, every link shows with its own sentence, after one shared read", async () => {
  api.get.mockResolvedValue({ data: OPEN });
  show();
  expect(await screen.findByTestId("a-link")).toHaveAttribute("href", "/billing/subscription");
  expect(screen.getByTestId("a-link-lead").textContent).toBe(" Upgrade on My Membership to do the thing.");
  expect(screen.getByTestId("b-link")).toBeInTheDocument();
  expect(screen.queryByTestId("b-link-lead")).toBeNull();
  expect(reads()).toBe(1);
});

test("closed, neither the link nor its sentence shows", async () => {
  api.get.mockResolvedValue({ data: { checkout_open: false } });
  show();
  await settle();
  expect(reads()).toBe(1);
  expect(screen.queryByTestId("a-link")).toBeNull();
  expect(screen.queryByTestId("a-link-lead")).toBeNull();
});

test("a link outside a scope shows nothing and reads nothing", async () => {
  api.get.mockResolvedValue({ data: OPEN });
  render(<MemoryRouter><ProviderPlanLink testid="a-link" lead="Upgrade." /></MemoryRouter>);
  await settle();
  expect(screen.queryByTestId("a-link")).toBeNull();
  expect(reads()).toBe(0);
});

describe("where My Membership would have nothing to choose, no link leads there", () => {
  test.each([
    ["a paid Stripe plan in force", { stripe_plan_in_force: true }],
    ["the Provider plan among the tiers in force", { plan_in_force_tiers: ["service_provider_premium"] }],
    ["a paid plan of their own", { subscription: { plan_tier_code: "service_provider_premium", status: "active" } }],
    ["a fee owed on its own card first", { debt: { fee_only: true } }],
  ])("%s", async (_name, me) => {
    api.get.mockResolvedValue({ data: { ...OPEN, ...me } });
    show();
    await settle();
    expect(reads()).toBe(1);
    expect(screen.queryByTestId("a-link")).toBeNull();
    expect(screen.queryByTestId("a-link-lead")).toBeNull();
  });

  test("an account that was rejected", async () => {
    mockContext.user = { id: "p1", role: "veterinarian", role_status: "rejected" };
    api.get.mockResolvedValue({ data: OPEN });
    show();
    await settle();
    expect(screen.queryByTestId("a-link")).toBeNull();
  });

  test("someone who is not a provider", async () => {
    mockContext.user = { id: "t1", role: "trainer" };
    api.get.mockResolvedValue({ data: OPEN });
    show();
    await settle();
    expect(screen.queryByTestId("a-link")).toBeNull();
  });
});

test("a plan chosen at sign-up and awaiting payment keeps the link: My Membership shows that payment", async () => {
  api.get.mockResolvedValue({ data: { ...OPEN, account: { scope: "own", plan_awaiting_payment: "service_provider_premium" } } });
  show();
  expect(await screen.findByTestId("a-link")).toBeInTheDocument();
});

describe("after the person or barn on the page changes", () => {
  test("an answer that lands after the change is not used", async () => {
    let answer;
    api.get.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    show();
    await settle();
    expect(reads()).toBe(1);
    live = false;
    await act(async () => { answer({ data: OPEN }); });
    await settle();
    expect(screen.queryByTestId("a-link")).toBeNull();
  });

  test("a link already shown goes away when the page's context locks", async () => {
    api.get.mockResolvedValue({ data: OPEN });
    show();
    await screen.findByTestId("a-link");
    act(() => lock());
    expect(screen.queryByTestId("a-link")).toBeNull();
    expect(screen.queryByTestId("a-link-lead")).toBeNull();
  });

  test("nothing is read for a context that has already changed", async () => {
    live = false;
    api.get.mockResolvedValue({ data: OPEN });
    show();
    await settle();
    expect(reads()).toBe(0);
    expect(screen.queryByTestId("a-link")).toBeNull();
  });
});

test("inside the app the links show without the read: the store's sheet is not governed by it", async () => {
  mockNative = true;
  api.get.mockResolvedValue({ data: { checkout_open: false } });
  show();
  expect(await screen.findByTestId("a-link")).toBeInTheDocument();
  expect(screen.getByTestId("a-link-lead")).toBeInTheDocument();
  expect(reads()).toBe(0);
});

test("an app build that cannot sell through the store shows no link and no upgrade sentence, and reads nothing", async () => {
  mockNative = true;
  mockStore = false;
  api.get.mockResolvedValue({ data: OPEN });
  show();
  await settle();
  expect(screen.queryByTestId("a-link")).toBeNull();
  expect(screen.queryByTestId("a-link-lead")).toBeNull();
  expect(reads()).toBe(0);
});
