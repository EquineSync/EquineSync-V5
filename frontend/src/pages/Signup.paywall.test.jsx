// Lead's ruling, 10 Nov 2026: "free" is never a self-serve horse owner's choice. The sign-up page records the owner
// plan even when a link names the free one, and the plan step offers no free card.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { set: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const PLANS = [
  { tier_code: "free", name: "Invited Horse Owner Portal", monthly_price_cents: 0 },
  { tier_code: "individual_owner", name: "Individual Owner", monthly_price_cents: 1500, stripe_provisioned: true },
];

beforeEach(() => {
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
