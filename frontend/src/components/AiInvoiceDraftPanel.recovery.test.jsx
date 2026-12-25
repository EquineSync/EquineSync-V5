import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiInvoiceDraftPanel from "./AiInvoiceDraftPanel";
import { api } from "../lib/api";

jest.mock("../lib/aiInvoicePreparationRecovery", () => ({ keepInvoicePreparation: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("react-router-dom", () => ({ Link: ({ to, children }) => <a href={to}>{children}</a> }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "issuer", barn_id: "barn", barn_name: "Synthetic Facility", role: "barn_manager" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, preserve: jest.fn(), complete: jest.fn(), status: "saved" }) }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));

const ROOT = "/billing/ai-invoice-drafts";
const unit = (id, state, outcome) => ({ id, state, outcome, evidence: { label: `Lesson ${id}` } });
let capability;

beforeEach(() => {
  jest.clearAllMocks();
  capability = { available: false, recovery_available: true, manual_path: "/billing",
    reason: "This optional AI billing lane is not activated or configured. Manual Billing remains available." };
  api.get.mockImplementation(async (path) => {
    if (path === `${ROOT}/capabilities`) return { data: capability };
    if (path === ROOT) return { data: { preparations: [{ id: "prep one", state: "partial", service_from: "2026-10-01",
      service_through: "2026-10-31", unit_count: 2, completed_count: 1 }] } };
    if (path === `${ROOT}/prep%20one/receipt-check`) return { data: { checked_commands: [], preparation: { id: "prep one", units: [
      unit("one", "completed", { invoice_id: "inv_1", invoice_number: "INV-0001" }), unit("two", "outcome_unknown", null)] } } };
    throw new Error(`Unexpected GET ${path}`);
  });
});

test("generation off with recovery on lists existing preparations and checks them read-only", async () => {
  const onOpenDraft = jest.fn().mockResolvedValue(true);
  render(<AiInvoiceDraftPanel onOpenDraft={onOpenDraft} />);
  expect(await screen.findByText(/New preparation is off/)).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Existing Preparations" })).toBeInTheDocument();
  expect(screen.getByText(/1 of 2 saved as drafts/)).toBeInTheDocument();
  expect(screen.queryByText("Open AI Draft Preparation")).not.toBeInTheDocument();
  expect(screen.getByText("Use manual Billing")).toHaveAttribute("href", "/billing");
  fireEvent.click(screen.getByRole("button", { name: "Check Saved Drafts" }));
  expect(await screen.findByText(/Outcome not confirmed/)).toBeInTheDocument();
  expect(screen.getByText(/look for this draft before creating another/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "INV-0001" }));
  expect(onOpenDraft).toHaveBeenCalledWith("inv_1");
  expect(api.post).not.toHaveBeenCalled();
});

test("recovery off shows only the manual path and makes no lane reads", async () => {
  capability = { ...capability, recovery_available: false };
  render(<AiInvoiceDraftPanel />);
  expect(await screen.findByText(/Manual Billing remains available/)).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`${ROOT}/capabilities`));
  expect(api.get).not.toHaveBeenCalledWith(ROOT);
  expect(screen.queryByText(/Existing Preparations/)).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Existing Preparations" })).not.toBeInTheDocument();
});

test("a failed check keeps held outcomes and says so", async () => {
  api.get.mockImplementation(async (path) => {
    if (path === `${ROOT}/capabilities`) return { data: capability };
    if (path === ROOT) return { data: { preparations: [{ id: "p", state: "partial", service_from: "2026-10-01", service_through: "2026-10-31", unit_count: 1, completed_count: 0 }] } };
    const error = new Error("denied"); error.response = { data: { detail: { message: "Current adult billing eligibility is required." } } }; throw error;
  });
  render(<AiInvoiceDraftPanel />);
  fireEvent.click(await screen.findByRole("button", { name: "Check Saved Drafts" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Current adult billing eligibility is required.");
});

test("a list load failure does not claim there are no preparations", async () => {
  api.get.mockImplementation(async (path) => {
    if (path === `${ROOT}/capabilities`) return { data: capability };
    throw new Error("network");
  });
  render(<AiInvoiceDraftPanel />);
  expect(await screen.findByRole("status")).toHaveTextContent("Existing preparations could not be loaded.");
  expect(screen.queryByText("No existing preparations.")).not.toBeInTheDocument();
});

test("checked counts replace the stale summary; unchecked and pending outcomes are labelled", async () => {
  api.get.mockImplementation(async (path) => {
    if (path === `${ROOT}/capabilities`) return { data: capability };
    if (path === ROOT) return { data: { preparations: [{ id: "p", state: "partial", service_from: "2026-10-01", service_through: "2026-10-31", unit_count: 2, completed_count: 0 }] } };
    return { data: { checked_commands: [{ request_id: "r", state: "check_failed" }], preparation: { id: "p", units: [
      unit("one", "completed", { invoice_id: "inv_1", invoice_number: "INV-0001" }), unit("two", "pending", null)] } } };
  });
  const onOpenDraft = jest.fn().mockRejectedValue(new Error("This saved draft is not available in the current invoice list."));
  render(<AiInvoiceDraftPanel onOpenDraft={onOpenDraft} />);
  expect(await screen.findByText(/0 of 2 saved as drafts/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check Saved Drafts" }));
  expect(await screen.findByText(/1 of 2 saved as drafts/)).toBeInTheDocument();
  expect(screen.getByText(/Outcome being checked/)).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Some outcomes could not be checked right now and are still held.");
  fireEvent.click(screen.getByRole("button", { name: "INV-0001" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("not available in the current invoice list"));
});
