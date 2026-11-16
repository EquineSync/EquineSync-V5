// Rehearsal finding R-1 (promotion 78, 16 Nov 2026): after Checkout the page said "You're on Starter_barn": the
// plan's stored code, capitalised by CSS. It now shows the plan's name from the catalog, and never the code.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionSuccess from "./SubscriptionSuccess";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "adult-a" }, refreshMe: jest.fn() }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

const PLANS = [{ tier_code: "starter_barn", name: "Starter Barn" }, { tier_code: "individual_owner", name: "Horse Owner" }];
const answers = ({ tier, plans }) => (path) => (path === "/billing/plans"
  ? (plans ? Promise.resolve({ data: plans }) : Promise.reject(new Error("refused")))
  : Promise.resolve({ data: { subscription: { plan_tier_code: tier, status: "active" } } }));
const view = () => <MemoryRouter initialEntries={["/billing/success?session_id=cs_test_1"]}><SubscriptionSuccess /></MemoryRouter>;
const heading = async () => (await screen.findByTestId("success-plan-heading")).textContent;

beforeEach(() => jest.clearAllMocks());

test.each([["starter_barn", "Starter Barn"], ["individual_owner", "Horse Owner"]])(
  "a %s plan is named as the catalog names it, never by its code", async (tier, name) => {
    api.get.mockImplementation(answers({ tier, plans: PLANS }));
    render(view());
    expect(await screen.findByText(name)).toBeInTheDocument();
    expect(await heading()).toBe(`You're on ${name}`);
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
