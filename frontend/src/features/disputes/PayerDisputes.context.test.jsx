// FF-27-R008 (B28), payer side, with the real operational context (PayerDisputes.test.jsx stubs it).
// GET /disputes lists every case the reader is a party to, in any barn: for a provider who also has a bill of their
// own, that includes the cases their clients opened against them (backend/core/dispute_cases.py `mine`). Those are
// not payer cases. A page sealed by a change of workspace sends no disputes read while it is sealed.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import OwnerProviderInvoicesCard from "../../components/OwnerProviderInvoicesCard";
import { activateBarnContext } from "../../components/BarnSwitcher";
import { activeBarn, api } from "../../lib/api";
import { registerRecoveryLifecycle } from "../../lib/recoveryLifecycle";

let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({
  ...jest.requireActual("../../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => mockUser?.barn_id, set: jest.fn() },
}));

const KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback", "service_complaint", "contractual_dispute"];
// The reader's own bill from another provider (My bills reads GET /billing/my-provider-invoices).
const MY_BILL = {
  id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open",
  items: [{ description: "Vaccine", amount: 30 }, { description: "Farm call", amount: 270 }],
};
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 2, invoice_id: "pinv-1",
  opened_by: "pro-1", respondent_user_id: "vet-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [{ step: "intake", at: "2026-12-01T10:00:00Z" }],
  created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
// A case a client opened against the reader's own business: the reader is its respondent and reads the whole row.
const AGAINST_ME = caseRow({
  id: "dsp-9", invoice_id: "pinv-77", opened_by: "owner-9", respondent_user_id: "pro-1", respondent_name: "Hoof Care",
  summary: "The left fore shoe came off the next day",
  lines: [{ index: 0, description: "Front shoes", line_amount: 120, disputed_amount: 60 }], disputed_amount: 60,
  links: [{ type: "invoice", id: "pinv-77", verified: true }], created_at: "2026-12-02T10:00:00Z",
});

function serve(items) {
  api.get.mockImplementation((url) => {
    if (url === "/billing/my-provider-invoices") return Promise.resolve({ data: [MY_BILL] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/disputes") return Promise.resolve({ data: { items, kinds: KINDS } });
    return Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  });
}
const disputeReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

beforeEach(() => {
  mockUser = { id: "pro-1", role: "service_provider", barn_id: "barn-1" };
  api.get.mockReset();
  api.post.mockReset();
  activeBarn.set.mockReset();
});

test("a provider's cases from their own clients stay off the payer card on My bills", async () => {
  serve([AGAINST_ME, caseRow()]);
  render(<OwnerProviderInvoicesCard endpoint="/billing/my-provider-invoices" />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("payer-dispute-dsp-9")).toBeNull();
  expect(screen.queryByText("The left fore shoe came off the next day")).toBeNull();
});

test("a switch refused by another workspace's recovery leaves the card sealed, and the sealed card reads no disputes", async () => {
  serve([caseRow()]);
  render(<OwnerProviderInvoicesCard endpoint="/billing/my-provider-invoices" />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(disputeReads()).toBe(1);
  // Another open workspace whose local draft journal can't be sealed answers false, as a failed journal does.
  const unregister = registerRecoveryLifecycle({ seal: async () => false });
  try {
    await act(async () => {
      await expect(activateBarnContext("barn-2")).rejects.toThrow("Private recovery needs attention before changing workspaces.");
    });
    // The switch stopped before choosing the other barn, so this page stays, sealed with the rest.
    expect(activeBarn.set).not.toHaveBeenCalled();
    await flush();
    expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull();
    expect(disputeReads()).toBe(1);
  } finally {
    unregister();
  }
});
