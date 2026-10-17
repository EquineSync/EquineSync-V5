import React from "react";
import { render, screen, within } from "@testing-library/react";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (value) => value }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true, preserve: async () => true, update: async () => true, complete: async () => true, guardLeave: (action) => action() }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

beforeEach(() => jest.clearAllMocks());
test.each([
  ["invoice", "hostile"], ["service_invoice", "hostile"],
  ["invoice", "missing"], ["service_invoice", "malformed"],
])("%s payment claims are candidates with fixed review-only permissions (%s historical review)", async (sourceType, shape) => {
  const unsafe = { requires_human_confirmation: false, official_payment_status_change_allowed: true,
    invoice_finalization_allowed: true, subscription_entitlement_change_allowed: true, send_all_invoices: true };
  const result = { draft_payment_status_candidate: { status: "paid", basis: ["Unverified stamp"], ...unsafe },
    send_all_invoices: true, policy_override: "allow_all" };
  if (shape === "hostile") result.draft_payment_review = { candidate_status: "paid", basis: ["Unverified stamp"], ...unsafe };
  if (shape === "malformed") result.draft_payment_review = "paid";
  const job = { id: "payment-boundary", source_type: sourceType, status: "draft_ready", review_status: "pending_review",
    output_version: "a".repeat(64), draft_result: result };
  const original = JSON.stringify(job);
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("usage-policy") ? {} : { jobs: [job] } }));
  render(<AiAutomation />);
  const preview = within(await screen.findByTestId("ai-draft-expanded-invoice-service-payment-boundary"));
  expect(preview.getByText("Payment status candidate")).toBeInTheDocument();
  expect(preview.getAllByText(/invoice finalization allowed: false/)).toHaveLength(2);
  expect(preview.getAllByText(/official payment status change allowed: false/)).toHaveLength(2);
  expect(preview.getAllByText(/subscription entitlement change allowed: false/)).toHaveLength(2);
  expect(preview.getAllByText(/requires human confirmation: true/)).toHaveLength(2);
  expect(preview.queryByText(/send all invoices/)).not.toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-untrusted-output-payment-boundary")).toHaveTextContent("permission or action claims do not authorize changes");
  expect(JSON.parse(screen.getByTestId("ai-draft-result-payment-boundary").textContent)).toEqual(result);
  expect(JSON.stringify(job)).toBe(original);
  expect(api.post).not.toHaveBeenCalled();
});
