// FF-01-R006 (R006-1c-3): a provider has no one barn, so the provider center's "Updated" badge tells its time on the
// viewer's own clock and says so.
// Lead's record (23 Nov 2026): "LastSyncedBadge barn clock goes to R006-1c."
// The lead's R006-1c rulings (28 Nov 2026): "PROVIDER: the viewer's own zone, as barnTime does, and the badge says which clock it
// is ("your time"), never a bare HH:MM that could be read as the barn's."
// The real badge; the clock is pinned (modern fake timers). The viewer's reading is made here the way the badge makes
// it, on whatever machine runs the test.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/ConnectStatusPanel", () => () => null);
jest.mock("../../components/HorseDocumentsSection", () => () => null);
jest.mock("./ProviderCredentialsCard", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
jest.mock("../../hooks/useWorkspaceEditor", () => () => ({ busy: false, error: null, disabled: false, sourceError: null, execute: jest.fn() }));

const LOADED = "2026-11-09T17:00:00.000Z";
const HOUR = 3_600_000;
const words = (text) => text.replace(/\s+/g, " ").trim();
const center = { provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, entitlements: { capabilities: {} },
  recent_vet_records: [], recent_farrier_records: [], visit_notes: [], shared_horses: [] };

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(LOADED));
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/service-provider/operating-center" ? center : { items: [] } }));
});
afterEach(() => { jest.useRealTimers(); });

test("over an hour later the provider's badge tells the viewer's time and says so, never a bare HH:MM", async () => {
  await act(async () => { render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>); });
  await act(async () => {});
  expect(words(screen.getByTestId("dashboard-last-synced").textContent)).toBe("Updated just now");
  jest.setSystemTime(new Date(Date.parse(LOADED) + 2 * HOUR));
  act(() => { jest.advanceTimersByTime(30_000); });
  const viewers = words(new Date(LOADED).toLocaleString([], { hour: "numeric", minute: "2-digit" }));
  expect(words(screen.getByTestId("dashboard-last-synced").textContent)).toBe(`Updated ${viewers}, your time`);
});
