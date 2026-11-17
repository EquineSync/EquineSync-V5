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
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: "barn_owner", barn_id: "barn-a" } }) }));

const OWNER = { id: "u1", role: "barn_owner", barn_id: "barn-a", minor_status: "adult" };
const view = (user = OWNER) => <MemoryRouter><SubscriptionResumeBanner user={user} /></MemoryRouter>;

beforeEach(() => jest.clearAllMocks());

// A checkout that expired never became a membership, so its sentence does not call it one (lead, 17 Nov).
test.each([["past_due", "Your membership is Payment past due."], ["canceled", "Your membership is Canceled."],
  ["unpaid", "Your membership is Unpaid."], ["incomplete_expired", "Your checkout expired."]])(
  "a %s plan is told in words, with no plan code", async (status, sentence) => {
    api.get.mockResolvedValue({ data: { subscription: { plan_tier_code: "starter_barn", status } } });
    render(view());
    const banner = await screen.findByTestId("dashboard-resume-banner");
    expect(banner).toHaveTextContent(sentence);
    expect(banner.textContent.toLowerCase()).not.toContain("starter_barn");
    if (status === "incomplete_expired") expect(banner.textContent).not.toContain("membership is");
    expect(screen.getByTestId("dashboard-resume-cta")).toHaveAttribute("href", "/billing/subscription");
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
