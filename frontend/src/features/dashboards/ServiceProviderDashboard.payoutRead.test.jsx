// FF-01-R006 (R006-1c-5): on the provider center, the payout panel's failed read is said in place, with Try again.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states". The panel reads once, when it is shown: its failed read, said in place, is its
// failed-refresh state.
// The real page and the real panel; the other panels are stood in for, as the page's other tests do.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/HorseDocumentsSection", () => () => null);
jest.mock("./ProviderCredentialsCard", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
jest.mock("../../hooks/useWorkspaceEditor", () => () => ({ busy: false, error: null, disabled: false, sourceError: null, execute: jest.fn() }));

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const CENTER = { provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, entitlements: { capabilities: {} },
  recent_vet_records: [], recent_farrier_records: [], visit_notes: [], shared_horses: [] };
const PAYOUTS = { status: "active", stripe_connect_account_id: "acct_1",
  payout_eligibility: { status: "eligible", reasons: [], next_action: "none", onboarding_link_available: true } };

beforeEach(() => { jest.clearAllMocks(); });

test("the payout panel's failed read is said in place on the provider center, with Try again and no toast", async () => {
  let status = 0;
  api.get.mockImplementation((url) => {
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: CENTER });
    if (url === "/service-provider/connect/status") return (status += 1) === 1 ? Promise.reject(fail(503)) : Promise.resolve({ data: PAYOUTS });
    return Promise.resolve({ data: { items: [] } });
  });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  const said = await screen.findByTestId("provider-connect-status-read-failed");
  expect(said).toHaveTextContent("Could not load payout status.");
  expect(screen.getByTestId("provider-connect-status")).toHaveTextContent("Payouts");
  expect(toast.error).not.toHaveBeenCalled();
  fireEvent.click(within(said).getByRole("button", { name: "Try again" }));
  // The status the panel shows, from its own attribute (StatusPill passes its `testid` through as a plain attribute).
  await waitFor(() => expect(screen.getByTestId("provider-connect-status")).toHaveAttribute("data-connect-status", "eligible"));
});
