// FF-01-R006 clause 4: the owner, guardian and rider homes let the person put their cards in their own order. The
// order is kept on the account (PUT /account/dashboard-order) and is display only: it rearranges the cards that
// role shows and never adds a card, a link or an action.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../lib/api";

let mockUser = null;
const mockRefreshMe = jest.fn();
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefreshMe }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { put: jest.fn() } }));
jest.mock("../../components/OwnerWellbeingPanel", () => () => null);
jest.mock("../../components/CompactBillingCard", () => () => null);
import PersonalDashboard from "./PersonalDashboard";

const DEFAULTS = {
  owner: ["my_horse", "daily_care", "requests", "documents", "messages"],
  guardian: ["rider_overview", "schedule", "progress_notes", "documents", "requests"],
  rider: ["schedule", "lessons", "goals", "documents", "messages"],
};
const ROLE = { owner: "horse_owner", guardian: "parent", rider: "rider" };

const shownOrder = () => screen.getAllByTestId(/^dashboard-card-/).map((el) => el.dataset.testid.replace("dashboard-card-", ""));
const links = () => screen.getAllByRole("link").map((a) => `${a.textContent}→${a.getAttribute("href")}`).sort();
const show = (profile, dashboardOrder, id = `u-${profile}`) => {
  mockUser = { id, role: ROLE[profile], workspace: "barn", barn_id: "barn-1", ...(dashboardOrder ? { dashboard_order: dashboardOrder } : {}) };
  return render(<MemoryRouter><PersonalDashboard profile={profile} /></MemoryRouter>);
};

beforeEach(() => {
  api.put.mockReset().mockResolvedValue({ data: {} });
  // As AuthContext's refreshMe does: the account is read again, so the user now carries the order just saved.
  mockRefreshMe.mockReset().mockImplementation(async () => {
    const [, body] = api.put.mock.calls[api.put.mock.calls.length - 1];
    mockUser = { ...mockUser, dashboard_order: { ...(mockUser.dashboard_order || {}), [body.dashboard]: body.order } };
    return mockUser;
  });
});

test("a saved order puts the person's cards in that order, the rest after in their starting place", () => {
  show("owner", { owner: ["messages", "documents"] });
  expect(shownOrder()).toEqual(["messages", "documents", "my_horse", "daily_care", "requests"]);
});

test.each(["owner", "guardian", "rider"])("on the %s home a saved order shows exactly that role's cards and links", (profile) => {
  const { unmount } = show(profile);
  const startingLinks = links();
  expect(shownOrder()).toEqual(DEFAULTS[profile]);
  unmount();
  // Every other home's card keys, made-up ones, and a repeat: none of them can add a card or a link here.
  const hostile = ["admin_tools", "billing", ...Object.values(DEFAULTS).flat(), "my_horse", "platform_admin"];
  show(profile, { owner: hostile, guardian: hostile, rider: hostile, facility: ["alerts"] });
  expect([...shownOrder()].sort()).toEqual([...DEFAULTS[profile]].sort());
  expect(links()).toEqual(startingLinks);
  expect(screen.queryByRole("button", { name: /^Move .+ (Up|Down)$|^Reset Order$/ })).toBeNull();
});

test("Arrange Cards shows each card's moves; a move is saved to the account and shown at once", async () => {
  show("owner");
  expect(screen.queryByRole("button", { name: /^Move .+ Up$/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  expect(screen.getByRole("button", { name: "Move My Horse Up" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Move Messages Down" })).toBeDisabled();
  const down = screen.getByRole("button", { name: "Move My Horse Down" });
  down.focus();
  fireEvent.click(down);
  expect(shownOrder()).toEqual(["daily_care", "my_horse", "requests", "documents", "messages"]);
  await waitFor(() => expect(mockRefreshMe).toHaveBeenCalledTimes(1));
  expect(api.put).toHaveBeenCalledWith("/account/dashboard-order",
    { dashboard: "owner", order: ["daily_care", "my_horse", "requests", "documents", "messages"] });
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Move My Horse Down" }));   // focus stays with the card
  expect(screen.queryByRole("alert")).toBeNull();
});

test("an order saved later on another device shows here once the account is read again", async () => {
  const view = show("owner");
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  fireEvent.click(screen.getByRole("button", { name: "Move My Horse Down" }));
  await waitFor(() => expect(mockRefreshMe).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(shownOrder()).toEqual(["daily_care", "my_horse", "requests", "documents", "messages"]);
  // The same person puts Messages first on another device, and this device reads the account again.
  mockUser = { ...mockUser, dashboard_order: { owner: ["messages"] } };
  await act(async () => { view.rerender(<MemoryRouter><PersonalDashboard profile="owner" /></MemoryRouter>); });
  expect(shownOrder()).toEqual(["messages", "my_horse", "daily_care", "requests", "documents"]);
});

test("when the account can't be read again after a save, the order just saved stays on screen", async () => {
  mockRefreshMe.mockResolvedValue(null);
  show("owner");
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  fireEvent.click(screen.getByRole("button", { name: "Move My Horse Down" }));
  await waitFor(() => expect(mockRefreshMe).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(shownOrder()).toEqual(["daily_care", "my_horse", "requests", "documents", "messages"]);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a card moved to the top hands the focus to its other button", async () => {
  show("rider");
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  const up = screen.getByRole("button", { name: "Move Lessons Up" });
  up.focus();
  fireEvent.click(up);
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  expect(shownOrder()[0]).toBe("lessons");
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Move Lessons Down" }));
});

test("a failed save puts the cards back and says so", async () => {
  api.put.mockRejectedValue({ response: { status: 503 } });
  show("guardian", { guardian: ["requests"] });
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  fireEvent.click(screen.getByRole("button", { name: "Move Rider Overview Up" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Your card order was not saved. Try again.");
  expect(shownOrder()).toEqual(["requests", "rider_overview", "schedule", "progress_notes", "documents"]);
  expect(mockRefreshMe).not.toHaveBeenCalled();
});

test("Reset Order shows only for a saved order, saves an empty one, and puts the cards back to the start", async () => {
  const { unmount } = show("owner");
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  expect(screen.queryByRole("button", { name: "Reset Order" })).toBeNull();
  unmount();
  show("owner", { owner: ["messages", "documents"] });
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  const reset = screen.getByRole("button", { name: "Reset Order" });
  reset.focus();
  fireEvent.click(reset);
  expect(shownOrder()).toEqual(DEFAULTS.owner);
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/account/dashboard-order", { dashboard: "owner", order: [] }));
  expect(screen.queryByRole("button", { name: "Reset Order" })).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Done" }));
});

test("Done puts the moves away; the order stays", async () => {
  show("rider", { rider: ["goals"] });
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("button", { name: /^Move .+ (Up|Down)$/ })).toBeNull();
  expect(within(screen.getByTestId("arrange-cards-bar")).getByRole("button", { name: "Arrange Cards" })).toBeInTheDocument();
  expect(shownOrder()[0]).toBe("goals");
});

test("another person signing in on the same device sees their own order, not the last person's", async () => {
  const view = show("owner", undefined, "first");
  fireEvent.click(screen.getByRole("button", { name: "Arrange Cards" }));
  fireEvent.click(screen.getByRole("button", { name: "Move My Horse Down" }));
  await waitFor(() => expect(mockRefreshMe).toHaveBeenCalled());
  expect(shownOrder()[0]).toBe("daily_care");
  mockUser = { id: "second", role: "horse_owner", workspace: "barn", barn_id: "barn-1" };
  await act(async () => { view.rerender(<MemoryRouter><PersonalDashboard profile="owner" /></MemoryRouter>); });
  expect(shownOrder()).toEqual(DEFAULTS.owner);
});
