// Rehearsal finding R-1 (promotion 78, 16 Nov 2026): after Checkout the page said "You're on Starter_barn": the
// plan's stored code, capitalised by CSS. It now shows the plan's name from the catalog, and never the code.
// R-1b (lead's review of #1542): once the plan is known the heading waits for the catalog, so it does not say
// "You're subscribed" and then change to the plan's name a moment later (a plan that arrives on a later poll, after
// the webhook, still changes it: that is what the poll is for). It reads "You're on the <name> plan", which holds
// for every name Checkout sells. The wait is bounded: the catalog only supplies a name.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionSuccess from "./SubscriptionSuccess";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "adult-a" }, refreshMe: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

// The catalog's own names (backend/core/billing_provisioning.py).
const PLANS = [{ tier_code: "starter_barn", name: "Starter Barn" }, { tier_code: "individual_owner", name: "Individual Horse Owner" },
  { tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program" }, { tier_code: "service_provider_premium", name: "Provider" }];
const answers = ({ tier, plans }) => (path) => (path === "/billing/plans"
  ? (plans ? Promise.resolve({ data: plans }) : Promise.reject(new Error("refused")))
  : Promise.resolve({ data: { subscription: { plan_tier_code: tier, status: "active" } } }));
const view = () => <MemoryRouter initialEntries={["/billing/success?session_id=cs_test_1"]}><SubscriptionSuccess /></MemoryRouter>;
// The heading as it is once the page has asked for the catalog: nothing is asserted before that read was made.
const heading = async () => {
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/billing/plans"));
  return (await screen.findByTestId("success-plan-heading")).textContent;
};

// The page has read the plan and applied it: the wait both the control and the held-back case use.
const settle = async () => {
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/subscriptions/me"));
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
};

beforeEach(() => jest.clearAllMocks());
afterEach(() => jest.useRealTimers());

test.each([["starter_barn", "Starter Barn"], ["individual_owner", "Individual Horse Owner"],
  ["trainer_no_lesson", "Trainer - No Lesson Program"], ["service_provider_premium", "Provider"]])(
  "a %s plan is named as the catalog names it, never by its code", async (tier, name) => {
    api.get.mockImplementation(answers({ tier, plans: PLANS }));
    render(view());
    expect(await heading()).toBe(`You're on the ${name} plan`);
    expect(screen.getByText(name)).toBeInTheDocument();
    expect(screen.getByTestId("subscription-success-page").textContent.toLowerCase()).not.toContain(tier);
  });

test("when the catalog cannot be read the page says the person is subscribed, and still never shows the code", async () => {
  api.get.mockImplementation(answers({ tier: "starter_barn", plans: null }));
  render(view());
  expect(await heading()).toBe("You're subscribed");
  expect(screen.getByTestId("subscription-success-page").textContent.toLowerCase()).not.toContain("starter_barn");
});

test("a plan the catalog does not list is not named by its code either", async () => {
  api.get.mockImplementation(answers({ tier: "legacy_plan_x", plans: PLANS }));
  render(view());
  expect(await heading()).toBe("You're subscribed");
  expect(screen.getByTestId("subscription-success-page").textContent.toLowerCase()).not.toContain("legacy_plan_x");
});

test("control: after that wait, with the catalog answered, the heading is on the page", async () => {
  api.get.mockImplementation(answers({ tier: "starter_barn", plans: PLANS }));
  render(view());
  await settle();
  expect(screen.getByTestId("success-plan-heading").textContent).toBe("You're on the Starter Barn plan");
});

test("with the plan read and the catalog still out, no heading is shown; it appears, named, when the catalog answers", async () => {
  let deliver;
  const catalog = new Promise((resolve) => { deliver = resolve; });
  api.get.mockImplementation((path) => (path === "/billing/plans" ? catalog
    : Promise.resolve({ data: { subscription: { plan_tier_code: "starter_barn", status: "active" } } })));
  render(view());
  await settle();                                             // the same wait as the control: the plan is applied
  expect(screen.queryByTestId("success-plan-heading")).toBeNull();
  expect(screen.queryByText("You're subscribed")).toBeNull();
  await act(async () => deliver({ data: PLANS }));
  expect(screen.getByTestId("success-plan-heading").textContent).toBe("You're on the Starter Barn plan");
});

test("a catalog that never answers does not hold the page: after a few seconds it says subscribed", async () => {
  jest.useFakeTimers();
  api.get.mockImplementation((path) => (path === "/billing/plans" ? new Promise(() => {})
    : Promise.resolve({ data: { subscription: { plan_tier_code: "starter_barn", status: "active" } } })));
  render(view());
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(screen.queryByTestId("success-plan-heading")).toBeNull();
  await act(async () => { jest.advanceTimersByTime(3999); });
  expect(screen.queryByTestId("success-plan-heading")).toBeNull();
  await act(async () => { jest.advanceTimersByTime(1); });
  expect(screen.getByTestId("success-plan-heading").textContent).toBe("You're subscribed");
  expect(screen.getByTestId("subscription-success-page").textContent.toLowerCase()).not.toContain("starter_barn");
});
