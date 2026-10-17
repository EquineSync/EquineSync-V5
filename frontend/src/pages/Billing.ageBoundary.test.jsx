import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

let mockUser;
const mockFinancialMount = jest.fn();
const mockFinancialUnmount = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../components/ConnectStatusPanel", () => function Connect() {
  const React = require("react");
  React.useEffect(() => { mockFinancialMount(); return () => mockFinancialUnmount(); }, []);
  return <div data-testid="financial-connect-child" />;
});
jest.mock("../components/BarnCatalogCard", () => () => <div data-testid="financial-catalogue-child" />);
jest.mock("../components/BarnRecurringChargesCard", () => () => <div data-testid="financial-recurring-child" />);
jest.mock("../components/AiInvoiceDraftPanel", () => () => <div data-testid="financial-ai-child" />);

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "issuer", barn_id: "barn-a", role: "barn_manager", minor_status: "adult", birthdate: "2000-01-01" };
  api.get.mockResolvedValue({ data: [] });
  useProtectedDraft.mockReturnValue({ ready: true, status: "ready", preserve: jest.fn(), complete: jest.fn(), update: jest.fn() });
});

const show = () => render(<MemoryRouter initialEntries={["/billing"]}><Billing /></MemoryRouter>);
const assertUnavailable = () => {
  expect(screen.getByRole("status")).toHaveTextContent("Billing is unavailable for this account");
  expect(screen.queryByTestId("billing-page")).not.toBeInTheDocument();
  expect(screen.queryByTestId("new-invoice-toggle")).not.toBeInTheDocument();
  for (const name of ["connect", "catalogue", "recurring", "ai"]) {
    expect(screen.queryByTestId(`financial-${name}-child`)).not.toBeInTheDocument();
  }
};

test.each([
  { minor_status: "minor" },
  { minor_status: " minor_under13 " },
  { minor_status: "unknown" },
  { minor_status: false },
  { birthdate: "2099-01-01" },
  { birthdate: "2000-02-30" },
  { birthdate: [] },
  { billing_capabilities: { manage_invoices: false, draft_invoices: true } },
])("direct Billing entry refuses restricted account %j before financial hooks or reads", async restriction => {
  mockUser = { ...mockUser, ...restriction };
  show();
  await act(async () => {});
  assertUnavailable();
  expect(mockFinancialMount).not.toHaveBeenCalled();
  expect(useProtectedDraft).not.toHaveBeenCalled();
  expect(api.get).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  { minor_status: "adult", birthdate: "2000-01-01", billing_capabilities: { manage_invoices: true } },
  { minor_status: undefined, birthdate: undefined, billing_capabilities: undefined },
])("authorized adult or unrecorded legacy account preserves the normal workspace %j", async identity => {
  mockUser = { ...mockUser, ...identity };
  show();
  expect(await screen.findByTestId("billing-page")).toBeVisible();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invoices"));
  expect(screen.getByTestId("new-invoice-toggle")).toBeVisible();
  expect(mockFinancialMount).toHaveBeenCalledTimes(1);
  expect(useProtectedDraft).toHaveBeenCalledWith(expect.objectContaining({ adapter: "invoice_send_attempts" }));
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  { minor_status: "minor" },
  { billing_capabilities: { manage_invoices: false } },
])("current identity restriction unmounts the workspace and late invoice read stays hidden %j", async restriction => {
  let resolveInvoices;
  api.get.mockImplementation(path => path === "/invoices"
    ? new Promise(resolve => { resolveInvoices = resolve; }) : Promise.resolve({ data: [] }));
  const view = show();
  await waitFor(() => expect(mockFinancialMount).toHaveBeenCalledTimes(1));
  const callsBefore = api.get.mock.calls.length;
  mockUser = { ...mockUser, ...restriction };
  view.rerender(<MemoryRouter initialEntries={["/billing"]}><Billing /></MemoryRouter>);
  assertUnavailable();
  expect(mockFinancialUnmount).toHaveBeenCalledTimes(1);
  const recoveryCalls = useProtectedDraft.mock.calls.length;
  await act(async () => resolveInvoices({ data: [{ id: "private-invoice", owner_name: "Private payer", total: 100 }] }));
  assertUnavailable();
  expect(screen.queryByText("Private payer")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(callsBefore);
  expect(useProtectedDraft).toHaveBeenCalledTimes(recoveryCalls);
  expect(api.post).not.toHaveBeenCalled();
});
