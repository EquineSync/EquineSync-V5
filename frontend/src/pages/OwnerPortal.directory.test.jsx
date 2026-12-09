// FF-27-R004 wiring: the owner portal (owners; barn admins and managers may open it too) offers "Find a provider" only
// once GET /directory/providers?limit=1 answers with a list. A trainer's home is the trainer dashboard
// (features/dashboards/Dashboards.directory.test.jsx).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, track: jest.fn(), activeBarn: { get: () => "barn" } }));
const mockAuth = { user: { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" } };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../components/Logo", () => ({ Logo: () => null }));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/OwnerDigestCard", () => () => null);
jest.mock("../components/OwnerUpdatesFeed", () => () => null);
jest.mock("../components/OwnerBillingCard", () => () => null);
jest.mock("../components/TrainerPackagesShop", () => () => null);
jest.mock("../components/OwnerUpcomingCard", () => () => null);
jest.mock("../components/OwnerProviderInvoicesCard", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => ({ MyLeaseeAccessCard: () => null }));
jest.mock("../components/HorseLedgerAccessPanel", () => ({ MyLedgerAccessCard: () => null }));
jest.mock("../hooks/useProtectedDraft", () => () => ({ ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: (action) => action() }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
import { api } from "../lib/api";
import OwnerPortal from "./OwnerPortal";

let directory;
beforeEach(() => {
  jest.clearAllMocks();
  mockAuth.user = { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
  api.get.mockImplementation((url, config) => {
    if (url === "/directory/providers") return directory(config);
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "sr-source" } });
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [] });
    return Promise.resolve({ data: [] });
  });
});
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test("no link while the directory is switched off", async () => {
  directory = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  await settle(); await settle();
  expect(api.get).toHaveBeenCalledWith("/directory/providers", expect.objectContaining({ params: { limit: 1 } }));
  expect(screen.queryByTestId("find-provider")).toBeNull();
});

test.each(["horse_owner", "barn_manager"])("a %s sees the link once the directory answers", async (role) => {
  mockAuth.user = { id: "u1", barn_id: "barn", role, full_name: "Someone" };
  directory = () => Promise.resolve({ data: { items: [], next: null } });
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByTestId("find-provider-link")).toHaveAttribute("href", "/directory");
});
