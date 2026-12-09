// FF-27-R008 wiring: the owner portal's provider invoices show disputes only where GET /disputes answers.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, track: jest.fn(), activeBarn: { get: () => "barn" } }));
const mockAuth = { user: { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" } };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../components/Logo", () => ({ Logo: () => null }));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/OwnerDigestCard", () => () => null);
jest.mock("../components/OwnerUpdatesFeed", () => () => null);
jest.mock("../components/OwnerBillingCard", () => () => null);
jest.mock("../components/TrainerPackagesShop", () => () => null);
jest.mock("../components/OwnerUpcomingCard", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => ({ MyLeaseeAccessCard: () => null }));
jest.mock("../components/HorseLedgerAccessPanel", () => ({ MyLedgerAccessCard: () => null }));
jest.mock("../hooks/useProtectedDraft", () => () => ({ ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: (action) => action() }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
import { api } from "../lib/api";
import OwnerPortal from "./OwnerPortal";

const INV = { id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Comet", total: 120, status: "open", items: [{ description: "Trim", amount: 120 }] };
const CASE = { id: "dsp-1", kind: "service_complaint", source: "provider_invoice", status: "submitted", invoice_id: "pinv-1",
  opened_by: "o1", respondent_user_id: "prov-1", lines: [], responses: [], created_at: "2026-12-01T10:00:00Z" };
let disputes;

beforeEach(() => {
  jest.clearAllMocks();
  mockAuth.user = { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "sr-source" } });
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    if (url.startsWith("/horse-ledger/")) return Promise.resolve({ data: { items: [] } });
    if (url === "/arena-schedule-share") return Promise.reject({ response: { status: 403 } });
    if (url === "/provider-invoices") return Promise.resolve({ data: [INV] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [] } });
    if (url === "/disputes") return disputes();
    return Promise.resolve({ data: [] });
  });
});
const view = () => render(<MemoryRouter><OwnerPortal /></MemoryRouter>);

test("switched off (404): the provider invoice shows and nothing about disputes", async () => {
  disputes = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  view();
  expect(await screen.findByTestId("owner-provider-invoice-pinv-1")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/disputes", expect.objectContaining({ _expectedUser: "o1", _expectedBarn: "barn" })));
  await act(async () => {});
  expect(screen.queryByTestId("owner-provider-invoice-raise-pinv-1")).toBeNull();
  expect(screen.queryByTestId("payer-disputes")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("switched on (200): the owner can raise a dispute and sees their case", async () => {
  disputes = () => Promise.resolve({ data: { items: [CASE], kinds: ["service_complaint"] } });
  view();
  expect(await screen.findByTestId("owner-provider-invoice-raise-pinv-1")).toBeInTheDocument();
  expect(screen.getByTestId("payer-dispute-dsp-1")).toHaveTextContent("Sent to the provider");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to acknowledge that the case was received.");
});

test("a reader who is not a horse owner gets no provider-invoice card and no dispute read", async () => {
  mockAuth.user = { id: "t1", barn_id: "barn", role: "trainer", full_name: "Tess" };
  disputes = () => Promise.resolve({ data: { items: [CASE], kinds: ["service_complaint"] } });
  view();
  await act(async () => {});
  await act(async () => {});
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/disputes");
  expect(screen.queryByTestId("payer-disputes")).toBeNull();
});
