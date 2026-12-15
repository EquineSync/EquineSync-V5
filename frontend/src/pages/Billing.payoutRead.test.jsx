// FF-01-R006 (R006-1c-5): on Billing, the barn payout panel's failed read is said in place, with Try again.
// The lead's ruling on 1c-5's reach (29 Nov 2026): "1c-5: choice A. Change the three components, so every surface that
// renders them gets the same states". The panel reads once, when it is shown: its failed read, said in place, is its
// failed-refresh state.
// The real page and the real panel; the other cards are stood in for, as the page's other tests do.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "issuer", barn_id: "barn-a", role: "barn_manager", minor_status: "adult", birthdate: "2000-01-01" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready" }) }));
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);
jest.mock("../components/AiInvoiceDraftPanel", () => () => null);

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: {} } });
const PAYOUTS = { status: "active", stripe_connect_account_id: "acct_1" };

beforeEach(() => { jest.clearAllMocks(); });

test("the barn payout panel's failed read is said in place on Billing, with Try again and no toast", async () => {
  let status = 0;
  api.get.mockImplementation((url) => {
    if (url === "/billing/connect/status") return (status += 1) === 1 ? Promise.reject(fail(503)) : Promise.resolve({ data: PAYOUTS });
    return Promise.resolve({ data: [] });
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const said = await screen.findByTestId("barn-connect-status-read-failed");
  expect(said).toHaveTextContent("Could not load payout status.");
  expect(screen.getByTestId("barn-connect-status")).toHaveTextContent("Barn payouts");
  expect(toast.error).not.toHaveBeenCalledWith("Could not load payout status.");
  fireEvent.click(within(said).getByRole("button", { name: "Try again" }));
  // The status the panel shows, from its own attribute (StatusPill passes its `testid` through as a plain attribute).
  await waitFor(() => expect(screen.getByTestId("barn-connect-status")).toHaveAttribute("data-connect-status", "active"));
});
