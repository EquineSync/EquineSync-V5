// B7-5 (screen audit, 4 Nov 2026): a guardian's tack and recurring orders were only on /my-horses, which refuses a parent.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet", owned: true }, { id: "h2", name: "Ward", guarded: true },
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

test("a guardian opens a ward's horse from here: it is their only way to that page", async () => {
  mockUser = { id: "p1", barn_id: "barn", role: "parent", full_name: "Pat" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("timeline-horse-h2"));
  expect(await screen.findByTestId("guardian-horse-open")).toHaveAttribute("href", "/owner/horses/h2");
});

test("a guardian who also owns a horse holds horse_owner and has the same link: it follows the ward, not the role", async () => {
  mockUser = { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("timeline-horse-h2"));
  expect(await screen.findByTestId("guardian-horse-open")).toHaveAttribute("href", "/owner/horses/h2");
});

test("a parent's own horse has no link: that page is for a ward's horse", async () => {
  mockUser = { id: "p1", barn_id: "barn", role: "parent", full_name: "Pat" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("timeline-horse-h1"));
  await waitFor(() => expect(screen.getByTestId("timeline-horse-h1").className).toContain("bg-equine-chosen"));
  expect(screen.queryByTestId("guardian-horse-open")).toBeNull();
});

test("an owner keeps them on My Horses, so the portal doesn't show them twice", async () => {
  mockUser = { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByTestId("owner-portal-page")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/owner-portal/horses", expect.anything()));
  expect(screen.queryByTestId("tack-list")).toBeNull();
  expect(screen.queryByTestId("orders-list")).toBeNull();
  await screen.findByTestId("timeline-horse-h1");
  expect(screen.queryByTestId("guardian-horse-open")).toBeNull();
});

test("the owner portal shop explains shared lesson credits for the rider and trainer", async () => {
  mockUser = { id: "owner1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
  const usualGet = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...args) => url === "/trainer-packages"
    ? Promise.resolve({ data: [{ id: "pkg1", name: "Four lessons", lesson_credits: 4, price: 100 }] })
    : usualGet(url, ...args));

  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const shop = within(screen.getByTestId("trainer-packages-shop"));
  await shop.findByText("Four lessons");
  expect(shop.getByText(
    "When a package covers a lesson, one credit is used when that rider’s lesson with the trainer is completed. " +
    "A rider's credits are shared: any of them can be used for the rider's lessons with that trainer, whoever bought them.",
    { exact: false },
  )).toBeVisible();
});
