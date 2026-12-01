// FF-01-R006 (R006-1c-5): on the provider center, the payout panel's failed read is said in place, with Try again.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states". The panel reads once, when it is shown: its failed read, said in place, is its
// failed-refresh state.
// The real page and the real panel; the other panels are stood in for, as the page's other tests do.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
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

const CENTER_URL = "/service-provider/operating-center";
const PAYOUT_URL = "/service-provider/connect/status";
const reads = (url) => api.get.mock.calls.filter(([requested]) => requested === url);
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};

beforeEach(() => { jest.resetAllMocks(); });

async function showFailedPayoutRead() {
  const center = deferred();
  const firstPayout = deferred();
  const retryPayout = deferred();
  api.get.mockImplementation((url) => {
    if (url === CENTER_URL) return center.promise;
    // Extra calls remain usable so the explicit read counts, not mock exhaustion, catch duplicates.
    if (url === PAYOUT_URL) return reads(PAYOUT_URL).length === 1 ? firstPayout.promise : retryPayout.promise;
    return Promise.resolve({ data: { items: [] } });
  });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  expect(screen.getByText("Loading provider work...")).toBeInTheDocument();
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(0);
  expect(screen.queryByTestId("provider-connect-status")).toBeNull();

  await act(async () => { center.resolve({ data: CENTER }); });
  expect(screen.queryByText("Loading provider work...")).toBeNull();
  expect(screen.getByTestId("dashboard-service-provider")).toHaveTextContent("Dr Avery");
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(1);
  expect(screen.queryByTestId("provider-connect-status")).toBeNull();

  await act(async () => { firstPayout.reject(fail(503)); });
  const said = screen.getByTestId("provider-connect-status-read-failed");
  expect(said).toHaveTextContent("Could not load payout status.");
  expect(within(said).getByText("Could not load payout status.")).toBeVisible();
  expect(screen.getByTestId("provider-connect-status")).toHaveTextContent("Payouts");
  expect(screen.getByTestId("provider-connect-status")).not.toHaveAttribute("data-connect-status");
  expect(within(said).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(toast.error).not.toHaveBeenCalled();
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(1);
  return { said, retryPayout };
}

function retryFailedPayoutRead(said) {
  fireEvent.click(within(said).getByRole("button", { name: "Try again" }));
  expect(within(said).getByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(said).toHaveTextContent("Could not load payout status.");
  expect(within(said).getByText("Could not load payout status.")).toBeVisible();
  expect(screen.getByTestId("provider-connect-status")).not.toHaveAttribute("data-connect-status");
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(2);
}

test("the payout panel's failed read is said in place on the provider center, with Try again and no toast", async () => {
  const { said, retryPayout } = await showFailedPayoutRead();
  retryFailedPayoutRead(said);
  await act(async () => { retryPayout.resolve({ data: PAYOUTS }); });
  // The status the panel shows, from its own attribute (StatusPill passes its `testid` through as a plain attribute).
  expect(screen.getByTestId("provider-connect-status")).toHaveAttribute("data-connect-status", "eligible");
  expect(screen.getByTestId("provider-connect-status")).toHaveTextContent("eligible");
  expect(screen.queryByTestId("provider-connect-status-read-failed")).toBeNull();
  expect(screen.queryByRole("button", { name: /Try again|Trying again/ })).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(2);
});

test.each([403, 404])("a payout retry refused with %s removes the failed panel after the read completes", async (status) => {
  const { said, retryPayout } = await showFailedPayoutRead();
  retryFailedPayoutRead(said);
  await act(async () => { retryPayout.reject(fail(status)); });
  expect(screen.getByTestId("dashboard-service-provider")).toHaveTextContent("Dr Avery");
  expect(screen.queryByTestId("provider-connect-status")).toBeNull();
  expect(screen.queryByTestId("provider-connect-status-read-failed")).toBeNull();
  expect(screen.queryByTestId("provider-connect-status-read-signed-out")).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(2);
});

test("a payout retry whose sign-in ended shows sign-in wording after the read completes, without retry or toast", async () => {
  const { said, retryPayout } = await showFailedPayoutRead();
  retryFailedPayoutRead(said);
  await act(async () => { retryPayout.reject(fail(401)); });
  expect(screen.getByTestId("provider-connect-status-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.getByTestId("provider-connect-status")).not.toHaveAttribute("data-connect-status");
  expect(screen.queryByTestId("provider-connect-status-read-failed")).toBeNull();
  expect(screen.queryByRole("button", { name: /Try again|Trying again/ })).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
  expect(reads(CENTER_URL)).toHaveLength(1);
  expect(reads(PAYOUT_URL)).toHaveLength(2);
});
