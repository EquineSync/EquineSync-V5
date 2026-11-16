// Rehearsal finding R-1 (promotion 78, 16 Nov 2026): after Checkout the page said "You're on Starter_barn": the
// plan's stored code, capitalised by CSS. It now shows the plan's name from the catalog, and never the code.
// R-1b (lead's review of #1542): the heading waits for the catalog, so it never says "You're subscribed" and then
// changes to the plan's name; and it reads "You're on the <name> plan", which holds for every name in the catalog.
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

beforeEach(() => jest.clearAllMocks());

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

test("the heading waits for the catalog: it never says subscribed and then changes to the plan's name", async () => {
  let deliver;
  const catalog = new Promise((resolve) => { deliver = resolve; });
  api.get.mockImplementation((path) => (path === "/billing/plans" ? catalog
    : Promise.resolve({ data: { subscription: { plan_tier_code: "starter_barn", status: "active" } } })));
  render(view());
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/subscriptions/me"));
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });     // the plan has been read; the catalog has not
  expect(screen.queryByTestId("success-plan-heading")).toBeNull();
  expect(screen.queryByText("You're subscribed")).toBeNull();
  await act(async () => deliver({ data: PLANS }));
  expect((await screen.findByTestId("success-plan-heading")).textContent).toBe("You're on the Starter Barn plan");
});
