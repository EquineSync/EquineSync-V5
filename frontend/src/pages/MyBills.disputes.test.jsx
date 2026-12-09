// FF-27-R008 wiring: My Bills shows disputes on provider invoices only where GET /disputes answers.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import MyBills from "./MyBills";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
}) }));

const INV = { id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open",
  items: [{ description: "Vaccine", amount: 30 }], payer_access: { access: "payer" } };
const CASE = { id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "received", invoice_id: "pinv-1",
  opened_by: "owner", respondent_user_id: "prov-1", lines: [], responses: [], created_at: "2026-12-01T10:00:00Z" };
let disputes;
let caps;

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "owner", role: "horse_owner", barn_id: "barn", minor_status: "adult" };
  caps = { my_bills: true };
  api.get.mockImplementation((url) => {
    if (url === "/billing/capabilities") return Promise.resolve({ data: caps });
    if (url === "/billing/my-provider-invoices") return Promise.resolve({ data: [INV] });
    if (url.endsWith("payment-options")) return Promise.resolve({ data: { rails: [] } });
    if (url === "/disputes") return disputes();
    return Promise.resolve({ data: [] });
  });
});
const view = () => render(<MemoryRouter initialEntries={["/my-bills"]}><MyBills /></MemoryRouter>);

test("switched off (404): the provider invoice shows and nothing about disputes", async () => {
  disputes = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  view();
  expect(await screen.findByTestId("owner-provider-invoice-pinv-1")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/disputes", expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn", params: { limit: 200 } })));
  await act(async () => {});
  expect(screen.queryByTestId("owner-provider-invoice-raise-pinv-1")).toBeNull();
  expect(screen.queryByTestId("payer-disputes")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("switched on (200): the payer can raise a dispute and sees their case with who acts next", async () => {
  disputes = () => Promise.resolve({ data: { items: [CASE], kinds: ["invoice_dispute"] } });
  view();
  expect(await screen.findByTestId("owner-provider-invoice-raise-pinv-1")).toBeInTheDocument();
  expect(screen.getByTestId("payer-dispute-dsp-1")).toHaveTextContent("Received by the provider");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to start the review, respond, or ask for information.");
});

test("without My Bills, the card and its dispute read never happen", async () => {
  caps = { my_bills: false };
  disputes = () => Promise.resolve({ data: { items: [CASE], kinds: ["invoice_dispute"] } });
  view();
  await act(async () => {});
  await act(async () => {});
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/disputes");
  expect(screen.queryByTestId("payer-disputes")).toBeNull();
});
