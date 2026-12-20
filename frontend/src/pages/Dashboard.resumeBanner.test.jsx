// R-1c (lead, 16 Nov 2026): the Dashboard's "Resume membership" banner said "Your starter_barn membership is ...":
// the plan's stored code. The subscription read carries no plan name, so the sentence names no plan.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { SubscriptionResumeBanner } from "./Dashboard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
let mockNative = false;
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => mockNative }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: "barn_owner", barn_id: "barn-a" } }) }));

const OWNER = { id: "u1", role: "barn_owner", barn_id: "barn-a", minor_status: "adult" };
const view = (user = OWNER) => <MemoryRouter><SubscriptionResumeBanner user={user} /></MemoryRouter>;

beforeEach(() => { jest.clearAllMocks(); mockNative = false; });

// A checkout that expired never became a membership, so its sentence does not call it one (lead, 17 Nov).
test.each([["past_due", "Your membership is Payment past due."], ["canceled", "Your membership is Canceled."],
  ["unpaid", "Your membership is Unpaid."], ["incomplete_expired", "Your checkout expired."]])(
  "a %s plan is told in words, with no plan code", async (status, sentence) => {
    api.get.mockResolvedValue({ data: { subscription: { plan_tier_code: "starter_barn", status } } });
    render(view());
    const banner = await screen.findByTestId("dashboard-resume-banner");
    expect(banner).toHaveTextContent(sentence);
    expect(banner.textContent.toLowerCase()).not.toContain("starter_barn");
    const cta = screen.getByTestId("dashboard-resume-cta");
    expect(cta).toHaveAttribute("href", "/billing/subscription");
    if (status === "incomplete_expired") {
      // Nothing of an expired checkout is a membership, or is there to resume or to keep (the lead, 17 Nov 2026).
      expect(banner).toHaveTextContent("No plan started. Start a new checkout on the My Membership page.");
      expect(cta).toHaveTextContent("Choose a plan");
      // The page it points to is named My Membership; that name aside, nothing in it is a membership.
      expect(banner.textContent.replaceAll("My Membership", "")).not.toMatch(/membership|resume|keep your/i);
    } else {
      expect(banner).toHaveTextContent("Resume from the My Membership page to keep your facility features.");
      expect(cta).toHaveTextContent("Resume membership");
    }
  });

test("a plan in good standing shows no banner", async () => {
  api.get.mockResolvedValue({ data: { subscription: { plan_tier_code: "starter_barn", status: "active" } } });
  const { container } = render(view());
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/subscriptions/me"));
  // The read has been applied: its promise has settled and its then, catch and finally have run.
  await act(async () => { await api.get.mock.results[0].value; await new Promise((resolve) => setTimeout(resolve)); });
  expect(screen.queryByTestId("dashboard-resume-banner")).toBeNull();
  expect(container.textContent).not.toContain("membership is");
});

// Inside the app the My Membership page starts no Checkout, so the banner does not send people there for one.
test("inside the app, an expired checkout's banner says what happened and opens the My Membership page", async () => {
  mockNative = true;
  api.get.mockResolvedValue({ data: { subscription: { plan_tier_code: "starter_barn", status: "incomplete_expired" } } });
  render(view());
  const banner = await screen.findByTestId("dashboard-resume-banner");
  expect(banner).toHaveTextContent("Your checkout expired.");
  expect(banner).toHaveTextContent("No plan started.");
  // The button names the page (My Membership); that name aside, nothing in it is a membership.
  expect(banner.textContent.replaceAll("My Membership", "")).not.toMatch(/start a new checkout|choose a plan|resume|membership/i);
  expect(screen.getByTestId("dashboard-resume-cta")).toHaveTextContent("Open My Membership");
  expect(screen.getByTestId("dashboard-resume-cta")).toHaveAttribute("href", "/billing/subscription");
});
