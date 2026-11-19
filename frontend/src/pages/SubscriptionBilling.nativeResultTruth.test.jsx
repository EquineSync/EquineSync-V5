import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";
import { toast } from "sonner";
import { presentStorePaywall, restoreStorePurchases, waitForStoreSubscription, openStoreCustomerCenter } from "../native/storeBilling";

let mockUser, mockBarn, mockNative, mockAvailable, mockSubscription;
const mockSeals = new Set();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockBarn }, fmtDate: v => v }));
jest.mock("../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: ({ seal }) => {
  mockSeals.add(seal); return () => mockSeals.delete(seal);
} }));
jest.mock("../hooks/useProtectedDraft", () => () => { throw new Error("Unexpected draft runtime"); });
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../components/BusinessReadinessPanel", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), message: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative,
  NATIVE_BILLING_NOTE: "Manage through the web", STORE_BILLING_UNAVAILABLE_NOTE: "Store unavailable",
  storeManagedNote: () => "Manage through the selling store" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(["apple", "google"]),
  storeBillingAvailable: () => mockAvailable, presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(),
  waitForStoreSubscription: jest.fn(), openStoreCustomerCenter: jest.fn() }));
jest.mock("@revenuecat/purchases-capacitor", () => { throw new Error("Real store SDK forbidden"); });
jest.mock("@revenuecat/purchases-capacitor-ui", () => { throw new Error("Real paywall SDK forbidden"); });

const plans = [{ tier_code: "starter_barn", name: "Starter Barn", monthly_price_cents: 1000, has_monthly: true }];
const view = () => <MemoryRouter><SubscriptionBilling /></MemoryRouter>;
const flush = () => act(async () => {});
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const messages = () => [toast.message, toast.success, toast.error].flatMap(fn => fn.mock.calls.map(([text]) => text)).join(" ");
const forbiddenCertainty = () => expect(messages()).not.toMatch(/nothing was charged|no purchases|purchase is confirmed|purchases restored|activating your plan/i);
let originalFetch, originalXHR, originalWebSocket;
let denyNetwork;
beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: "synthetic-adult", barn_id: "synthetic-barn", role: "barn_manager", minor_status: "adult" };
  mockBarn = "synthetic-barn"; mockNative = true; mockAvailable = true; mockSubscription = null;
  api.get.mockImplementation(path => {
    if (!['/subscriptions/me', '/billing/usage', '/billing/plans'].includes(path)) throw new Error(`Unexpected read: ${path}`);
    return Promise.resolve({ data: path === '/subscriptions/me' ? { subscription: mockSubscription }
      : path === '/billing/plans' ? plans : { plan_tier_code: mockSubscription?.plan_tier_code || 'free', usage: {} } });
  });
  api.post.mockImplementation(() => { throw new Error("Financial write forbidden"); });
  presentStorePaywall.mockResolvedValue({ outcome: "error" });
  restoreStorePurchases.mockResolvedValue({ restored: false });
  waitForStoreSubscription.mockResolvedValue(null);
  openStoreCustomerCenter.mockResolvedValue({ opened: true });
  originalFetch = global.fetch; originalXHR = global.XMLHttpRequest; originalWebSocket = global.WebSocket;
  denyNetwork = jest.fn(() => { throw new Error("Real network forbidden"); });
  global.fetch = denyNetwork; global.XMLHttpRequest = denyNetwork; global.WebSocket = denyNetwork;
});
afterEach(() => {
  try {
    cleanup();
    expect(api.post).not.toHaveBeenCalled();
    expect(denyNetwork).not.toHaveBeenCalled();
    expect(mockSeals.size).toBe(0);
  } finally {
    global.fetch = originalFetch; global.XMLHttpRequest = originalXHR; global.WebSocket = originalWebSocket;
  }
});
async function start(kind) {
  const mounted = render(view());
  const button = await screen.findByTestId(kind === "purchase" ? "plan-cta-starter_barn" : "subscription-store-restore-btn");
  fireEvent.click(button); await flush(); return mounted;
}

test.each([{ outcome: "error" }, { outcome: "unknown" }, {}, null])("purchase uncertainty is neutral: %j", async result => {
  presentStorePaywall.mockResolvedValue(result);
  await start("purchase");
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("couldn't confirm the purchase outcome"));
  forbiddenCertainty();
  expect(presentStorePaywall).toHaveBeenCalledTimes(1);
  expect(waitForStoreSubscription).not.toHaveBeenCalled();
  expect(screen.getByTestId('subscription-plan-tier')).toHaveTextContent('Free');
});

test.each(["cancelled", "not_presented", "unavailable"])("preserves purchase %s behavior", async outcome => {
  presentStorePaywall.mockResolvedValue({ outcome }); await start("purchase");
  if (outcome === "unavailable") expect(toast.error).toHaveBeenCalledWith("This plan is not available in the app yet.");
  else expect(messages()).toBe("");
  expect(waitForStoreSubscription).not.toHaveBeenCalled();
});

test.each([
  { restored: false, reason: "failed" }, { restored: false, reason: "plugin_unavailable" },
  { restored: false, reason: "not_native_or_no_key" }, { restored: false, activeSubscriptions: [] },
  { restored: false, activeSubscriptions: {} }, {}, null,
])("restore hints cannot establish no purchases: %j", async result => {
  restoreStorePurchases.mockResolvedValue(result); await start("restore");
  expect(toast.message).toHaveBeenCalledWith(expect.stringContaining("couldn't confirm a restored subscription"));
  forbiddenCertainty(); expect(restoreStorePurchases).toHaveBeenCalledTimes(1);
  expect(waitForStoreSubscription).not.toHaveBeenCalled();
});

test.each(["purchase", "restore"])("rejected %s promise retains uncertainty and releases busy state", async kind => {
  (kind === "purchase" ? presentStorePaywall : restoreStorePurchases).mockRejectedValue(new Error('lost response'));
  await start(kind); forbiddenCertainty(); expect(messages()).toMatch(/couldn't confirm/);
  expect(screen.getByTestId(kind === "purchase" ? "plan-cta-starter_barn" : "subscription-store-restore-btn")).toBeEnabled();
  expect(waitForStoreSubscription).not.toHaveBeenCalled();
});

test.each(["purchased", "restored"])("store %s is not backend confirmation", async outcome => {
  presentStorePaywall.mockResolvedValue({ outcome }); const wait = deferred();
  waitForStoreSubscription.mockReturnValue(wait.promise); await start("purchase");
  expect(messages()).toMatch(/store reported/); expect(messages()).not.toMatch(/still pending/);
  expect(screen.getByTestId('subscription-plan-tier')).toHaveTextContent('Free');
  expect(waitForStoreSubscription).toHaveBeenCalledWith({ planCode: "starter_barn", isCurrent: expect.any(Function),
    requestConfig: { _expectedUser: "synthetic-adult", _expectedBarn: "synthetic-barn" } });
  await act(async () => wait.resolve(null));
  expect(messages()).toMatch(/confirmation is still pending/); forbiddenCertainty();
  expect(screen.queryByTestId('subscription-store-manage-btn')).not.toBeInTheDocument();
  expect(presentStorePaywall).toHaveBeenCalledTimes(1);
});

test.each([["synthetic-product"], "malformed-active-string", { length: 1 }].map(value => [value]))("restore truthy hint still needs backend: %j", async activeSubscriptions => {
  restoreStorePurchases.mockResolvedValue({ restored: true, activeSubscriptions });
  await start("restore"); expect(messages()).toMatch(/Restore requested/); expect(messages()).toMatch(/still pending/);
  forbiddenCertainty(); expect(screen.getByTestId('subscription-plan-tier')).toHaveTextContent('Free');
  expect(waitForStoreSubscription).toHaveBeenCalledTimes(1);
});

test.each(["purchase", "restore"])("%s backend-confirmed reload governs displayed source", async kind => {
  presentStorePaywall.mockResolvedValue({ outcome: "purchased" }); restoreStorePurchases.mockResolvedValue({ restored: true });
  const wait = deferred(); waitForStoreSubscription.mockReturnValue(wait.promise); await start(kind);
  expect(screen.getByTestId('subscription-plan-tier')).toHaveTextContent('Free');
  mockSubscription = { plan_tier_code: "starter_barn", billing_provider: "apple", status: "active" };
  await act(async () => wait.resolve(mockSubscription));
  expect(screen.getByTestId('subscription-plan-tier').textContent).toBe('Starter Barn');
  expect(screen.getByTestId('subscription-store-manage-btn')).toBeInTheDocument();
  expect(screen.queryByTestId('subscription-manage-stripe-btn')).not.toBeInTheDocument(); forbiddenCertainty();
});

const transitions = ["actor", "barn", "minor", "lock", "unmount"];
async function invalidate(kind, mounted) {
  if (kind === 'unmount') mounted.unmount();
  else if (kind === 'lock') await act(async () => mockSeals.forEach(seal => seal()));
  else { if (kind === 'actor') mockUser = { ...mockUser, id: 'other-adult' };
    if (kind === 'barn') mockBarn = 'other-barn';
    if (kind === 'minor') mockUser = { ...mockUser, minor_status: 'minor_13_to_17' };
    mounted.rerender(view()); await flush(); }
}
test.each(["purchase", "restore"].flatMap(kind => transitions.map(change => [kind, change])))('late %s result after %s is ignored', async (kind, change) => {
  const reply = deferred(); (kind === 'purchase' ? presentStorePaywall : restoreStorePurchases).mockReturnValue(reply.promise);
  const mounted = await start(kind); await invalidate(change, mounted);
  const reads = api.get.mock.calls.length;
  await act(async () => reply.resolve(kind === 'purchase' ? { outcome: 'purchased' } : { restored: true }));
  expect(messages()).toBe(''); expect(waitForStoreSubscription).not.toHaveBeenCalled(); expect(api.get).toHaveBeenCalledTimes(reads);
});
test.each(["purchase", "restore"].flatMap(kind => transitions.map(change => [kind, change])))('late %s confirmation after %s cannot refresh another context', async (kind, change) => {
  presentStorePaywall.mockResolvedValue({ outcome: 'purchased' }); restoreStorePurchases.mockResolvedValue({ restored: true });
  const reply = deferred(); waitForStoreSubscription.mockReturnValue(reply.promise);
  const mounted = await start(kind); const guard = waitForStoreSubscription.mock.calls[0][0].isCurrent;
  await invalidate(change, mounted); const reads = api.get.mock.calls.length; const before = messages();
  expect(guard()).toBe(false); await act(async () => reply.resolve(null));
  expect(messages()).toBe(before); expect(api.get).toHaveBeenCalledTimes(reads);
});

test.each([[true, 'stripe', 'subscription-native-portal-note'], [false, 'apple', 'subscription-store-managed-note'], [false, 'stripe', 'subscription-manage-stripe-btn']])('selling-source controls preserved: native=%s source=%s', async (native, source, expected) => {
  mockNative = native; mockSubscription = { plan_tier_code: 'starter_barn', billing_provider: source, status: 'active' };
  render(view()); expect(await screen.findByTestId(expected)).toBeInTheDocument();
  expect(presentStorePaywall).not.toHaveBeenCalled(); expect(restoreStorePurchases).not.toHaveBeenCalled();
});
test('unavailable native billing offers no purchase action', async () => {
  mockAvailable = false; render(view()); expect(await screen.findByTestId('subscription-store-unavailable-note')).toHaveTextContent('Store unavailable');
  expect(screen.queryByTestId('plan-cta-starter_barn')).not.toBeInTheDocument(); expect(presentStorePaywall).not.toHaveBeenCalled();
});

// R-1c follow-up, independent review (17 Nov 2026): inside the app the page offers no Checkout, so the words for an
// expired web checkout, and for an account the page could not read, may not point at one.
const EXPIRED = { plan_tier_code: "starter_barn", status: "incomplete_expired", billing_provider: "stripe", billing_cycle: "monthly" };

test("in the app, an expired web checkout's card says what happened and promises nothing the app does not offer", async () => {
  mockSubscription = EXPIRED;
  render(view());
  expect((await screen.findByTestId("subscription-resume-words")).textContent)
    .toBe("Your checkout for the Starter Barn plan expired before it was paid, so no plan started.");
  expect(screen.getByTestId("subscription-resume-card").textContent).not.toMatch(/pick a cycle|below|refresh|resume/i);
  expect(screen.queryByTestId("subscription-plan-grid")).toBeNull();
});

test("in the app, with the plan list unread, that card does not promise options a refresh cannot bring", async () => {
  mockSubscription = EXPIRED;
  api.get.mockImplementation(path => (path === '/billing/plans' ? Promise.reject({ response: { status: 403 } })
    : Promise.resolve({ data: path === '/subscriptions/me' ? { subscription: mockSubscription } : { plan_tier_code: 'starter_barn', usage: {} } })));
  render(view());
  expect((await screen.findByTestId("subscription-resume-words")).textContent)
    .toBe("Your checkout expired before it was paid, so no plan started.");
});

test.each([
  ["whose billing could not be read", () => Promise.reject({ response: { status: 503, data: { detail: "Service unavailable" } } }), false],
  ["with a plan in force that the page has no row for", () => Promise.resolve({ data: { subscription: null, stripe_plan_in_force: true, plan_in_force_tiers: ["starter_barn"] } }), false],
  ["read as having no plan and nothing in force", () => Promise.resolve({ data: { subscription: null } }), true],
])("in the app, an account %s is told to choose a plan below only when one is there to choose", async (_name, me, told) => {
  api.get.mockImplementation(path => (path === '/subscriptions/me' ? me()
    : Promise.resolve({ data: path === '/billing/plans' ? plans : { plan_tier_code: 'free', usage: {} } })));
  render(view());
  await screen.findByTestId("subscription-plan-tier");
  await flush();
  expect(screen.queryByText("Choose a plan below to subscribe in the app.") !== null).toBe(told);
  expect(screen.queryByTestId("plan-cta-starter_barn") !== null).toBe(told);       // a plan to choose is below exactly then
});
