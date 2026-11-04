// B7-5 (screen audit, 4 Nov 2026): a guardian's tack and recurring orders were only on /my-horses, which refuses a parent.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockUser;
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, track: jest.fn(), activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../components/Logo", () => ({ Logo: () => null }));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/OwnerDigestCard", () => () => null);
jest.mock("../components/OwnerUpdatesFeed", () => () => null);
jest.mock("../components/OwnerBillingCard", () => () => null);
jest.mock("../components/TrainerPackagesShop", () => () => null);
jest.mock("../components/OwnerUpcomingCard", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => ({ MyLeaseeAccessCard: () => null }));
jest.mock("../components/HorseLedgerAccessPanel", () => ({ MyLedgerAccessCard: () => null }));
jest.mock("../components/OwnerTackCard", () => () => <div data-testid="tack-list" />);
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: ({ horses }) => <div data-testid="orders-list">{horses.map((h) => h.name).join()}</div> }));
jest.mock("../hooks/useProtectedDraft", () => () => ({ ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: (action) => action() }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
import { api } from "../lib/api";
import OwnerPortal from "./OwnerPortal";

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "v" } });
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet", owned: true }, { id: "h2", name: "Ward" },
      { id: "h3", name: "Merged", owned: true, lifecycle_state: "merged" }] });
    if (url === "/arena-schedule-share") return Promise.reject({ response: { status: 403 } });
    return Promise.resolve({ data: [] });
  });
});

test("a guardian has their tack and recurring orders here, naming only live horses they own: the server refuses any other", async () => {
  mockUser = { id: "p1", barn_id: "barn", role: "parent", full_name: "Pat" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByTestId("tack-list")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("orders-list").textContent).toBe("Comet"));
});

test("a guardian opens the horse's documents and details from here: it is their only way to that page", async () => {
  mockUser = { id: "p1", barn_id: "barn", role: "parent", full_name: "Pat" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const link = await screen.findByTestId("guardian-horse-open");
  expect(link).toHaveAttribute("href", "/owner/horses/h1");
});

test("an owner keeps them on My Horses, so the portal doesn't show them twice", async () => {
  mockUser = { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByTestId("owner-portal-page")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/owner-portal/horses", expect.anything()));
  expect(screen.queryByTestId("tack-list")).toBeNull();
  expect(screen.queryByTestId("orders-list")).toBeNull();
  expect(screen.queryByTestId("guardian-horse-open")).toBeNull();
});
