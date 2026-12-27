// #1587 PR 4 with #2091 (the lead's review of #2102): a guardian who hasn't picked their colors sees the color choice
// first; the reminder to agree for a child sits underneath, and works once the choice closes. Neither remounts the other.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./Sidebar", () => () => <nav>Menu</nav>);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn() },
  activeBarn: { get: () => "barn-a" },
  sessionIdentity: { get: () => null, version: () => 1, credentialsCurrent: () => true },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const AVA = { student_profile_id: "sp_ava", name: "Ava", state: "none" };
const listing = (items) => ({ data: { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION, items } });
const childrenReads = () => api.get.mock.calls.filter(([url]) => url === "/me/guardian-terms").length;

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  api.get.mockImplementation((url) => url === "/me/guardian-terms"
    ? Promise.resolve(listing([AVA])) : Promise.reject(new Error("offline")));
  api.post.mockResolvedValue(listing([]));
  useAuth.mockReturnValue({ loading: false, refreshMe: async () => null, user: {
    id: "parent_pat", role: "horse_owner", full_name: "Pat", barn_id: "barn-a", choose_look: true, guardian_terms: true } });
});

test("with both flags on, the color choice comes first and the reminder underneath works once it closes", async () => {
  render(<MemoryRouter initialEntries={["/dashboard"]}><AppShell /></MemoryRouter>);
  await act(async () => {});
  expect(screen.getByTestId("look-first-choice")).toBeInTheDocument();
  await waitFor(() => expect(childrenReads()).toBe(1));

  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByTestId("look-first-choice")).toBeNull());

  fireEvent.click(screen.getByTestId("guardian-terms-toggle"));
  const row = screen.getByTestId("guardian-terms-row-sp_ava");
  fireEvent.click(within(row).getByLabelText(/Terms of Service .* for Ava/));
  fireEvent.click(within(row).getByLabelText(/Privacy Policy .* for Ava/));
  fireEvent.click(within(row).getByRole("button", { name: "Agree for Ava" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/me/guardian-terms/sp_ava", expect.objectContaining({
    accept_terms: true, accept_privacy: true })));
  await waitFor(() => expect(screen.queryByTestId("guardian-terms-prompt")).toBeNull());

  // Closing the choice didn't remount the reminder (its list was read once), and agreeing didn't bring the choice back.
  expect(childrenReads()).toBe(1);
  expect(screen.queryByTestId("look-first-choice")).toBeNull();
});
