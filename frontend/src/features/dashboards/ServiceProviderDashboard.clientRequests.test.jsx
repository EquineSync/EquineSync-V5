// P2 (lead, 12 Nov 2026): a client request reads the same for every address until the owner approves. The server
// sends no name, account or delivery result; the card shows the address typed, the plain status, and a toast that
// says "saved" (a held recipient was sent nothing).
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
const mockEditors = {};
jest.mock("../../hooks/useWorkspaceEditor", () => (config) => {
  mockEditors[config.adapter] = config;
  return { busy: false, error: null, disabled: false, sourceError: null, execute: jest.fn() };
});

const REQUESTS = [
  { id: "r1", owner_email: "known@example.com", status: "pending", horse_ids: [] },
  // An older server's field: the card no longer reads it, so it can never show "awaiting signup".
  { id: "r2", owner_email: "nobody@example.com", status: "pending", awaiting_signup: true, horse_ids: [] },
  { id: "r3", owner_email: "declined@example.com", status: "declined", horse_ids: [] },
  { id: "r4", owner_email: "olive@example.com", status: "approved", owner_name: "Olive Owner", horse_ids: ["h1"] },
];
const center = { ...routes.successor_center, handovers_enabled: false,
  entitlements: { ...routes.center.entitlements, capabilities: { ...routes.center.entitlements.capabilities, client_invites: "granted" } },
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [] };

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => {
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: center });
    if (url === "/service-provider/client-requests") return Promise.resolve({ data: REQUESTS });
    return Promise.resolve({ data: { items: [] } });
  });
});

test("rows show the address typed and the plain status; only an approved row names the owner", async () => {
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  const list = await screen.findByTestId("provider-client-requests");
  expect(within(screen.getByTestId("provider-client-request-r1")).getAllByText("known@example.com").length).toBeGreaterThan(0);
  expect(within(screen.getByTestId("provider-client-request-r2")).getByText("pending")).toBeInTheDocument();
  expect(within(screen.getByTestId("provider-client-request-r3")).getByText("declined")).toBeInTheDocument();
  expect(within(screen.getByTestId("provider-client-request-r4")).getByText("Olive Owner")).toBeInTheDocument();
  expect(within(list).queryByText(/awaiting signup/i)).toBeNull();
});

test("the toast says saved, with no email status", async () => {
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  await screen.findByTestId("provider-client-requests");
  mockEditors.provider_client_editor.onSuccess({ id: "r5", status: "pending", mail_status: "not_sent" });
  expect(toast.success).toHaveBeenCalledWith("Request saved. Nothing is shared until the client approves.");
});
