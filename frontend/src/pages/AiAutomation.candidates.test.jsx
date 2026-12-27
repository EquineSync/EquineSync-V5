import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (value) => value }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true, preserve: async () => true, update: async () => true, complete: async () => true, guardLeave: (action) => action() }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

const blankInventory = { item_name: null, quantity: null, category: null, review_status: "needs_review", source_confidence: null, notes: [] };
const blankWork = { title: null, details: null, priority: "standard", review_status: "needs_review", source_confidence: null };
let result;
beforeEach(() => {
  jest.clearAllMocks();
  result = {};
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("usage-policy") ? {} : { jobs: [{
    id: "candidate-job", source_type: "voice_transcript", status: "draft_ready", review_status: "pending_review",
    output_version: "a".repeat(64), draft_result: result,
  }] } }));
});

test("legacy blank templates do not create visible candidates or official-save buttons", async () => {
  result = {
    draft_inventory_candidates: [blankInventory], draft_work_ticket_candidates: [blankWork],
    draft_invoice_candidates: [{ total: null, payment_status_candidate: "review_required", review_status: "needs_review" }],
    draft_tasks: ["  ", {}], review_questions: ["Which stall needs a repair?"],
  };
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-result-candidate-job");
  expect(screen.queryByTestId("ai-draft-inventory-candidates-candidate-job")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-official-save-panel-candidate-job")).not.toBeInTheDocument();
  expect(screen.getByText("Which stall needs a repair?")).toBeInTheDocument();
  const preview = within(screen.getByTestId("ai-draft-expanded-voice-capture-candidate-job"));
  expect(preview.queryByText("Invoice candidates")).not.toBeInTheDocument();
  expect(preview.queryByText("Work-ticket candidates")).not.toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-result-candidate-job")).toHaveTextContent('"draft_inventory_candidates"');
  expect(api.post).not.toHaveBeenCalled();
});

test("zero inventory values survive filtering and stay bound to the reviewed save", async () => {
  result = { draft_inventory_candidates: [blankInventory, { item_name: "Feed", quantity: 0, source_confidence: 0, reorder_candidate: false }] };
  api.post.mockRejectedValue(new Error("Synthetic response loss"));
  render(<AiAutomation />);
  expect(await screen.findByTestId("ai-draft-inventory-edit-quantity-candidate-job-0")).toHaveValue("0");
  expect(screen.queryByTestId("ai-draft-inventory-candidate-candidate-job-1")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-candidate-job"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-candidate-job")).toHaveTextContent("Confirm Inventory Save");
  const submit = screen.getByTestId("ai-draft-official-save-confirm-submit-candidate-job");
  expect(submit).toBeDisabled();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-checkbox-candidate-job"));
  await userEvent.click(submit);
  expect(api.post.mock.calls[0][1].items).toHaveLength(1);
  expect(api.post.mock.calls[0][1].items[0]).toMatchObject({ name: "Feed", quantity: 0, source_confidence: 0 });
  expect(api.post.mock.calls[0][1].expected_output_version).toBe("a".repeat(64));
});

test("an incomplete uncertain item remains available to correct, without inventing its name", async () => {
  result = { draft_inventory_candidates: [blankInventory, { notes: ["Unreadable bag label; confirm contents"], quantity: null }] };
  render(<AiAutomation />);
  expect(await screen.findByTestId("ai-draft-inventory-edit-item_name-candidate-job-0")).toHaveValue("");
  expect(screen.getByTestId("ai-draft-inventory-candidate-notes-candidate-job-0")).toHaveTextContent("Unreadable bag label");
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-candidate-job"));
  expect(screen.queryByTestId("ai-draft-official-save-confirm-candidate-job")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("substantive repair and zero invoice facts remain while blank sibling rows disappear", async () => {
  result = {
    draft_work_ticket_candidates: [blankWork, { title: "Repair stall latch", details: "Stall number uncertain", confidence: 0.2 }],
    draft_invoice_candidates: [{ total: null, review_status: "needs_review" }, { total: 0, notes: ["No charge shown"] }],
  };
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-expanded-voice-capture-candidate-job");
  const preview = within(screen.getByTestId("ai-draft-expanded-voice-capture-candidate-job"));
  expect(preview.getByText("Invoice candidates")).toBeInTheDocument();
  expect(preview.getByText(/total: 0/)).toBeInTheDocument();
  expect(preview.getByText(/Repair stall latch/)).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-work-candidate-job"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-candidate-job")).toHaveTextContent("Confirm Work Tickets Save");
  expect(api.post).not.toHaveBeenCalled();
});
