import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";
import fixtures from "../testFixtures/aiUploadObservations.json";
import { toast } from "sonner";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (x) => x }));
let mockReview;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  if (options.adapter === "ai_review") mockReview = options;
  return { ready: true, status: "saved", preserve: async () => true, complete: async () => true, guardLeave: (fn) => fn() };
} }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "actor", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);
jest.mock("../components/AiWorkflowPanel", () => () => null);
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
const job = (kind) => ({ ...fixtures[kind], id: "observed", output_version: "a".repeat(64), status: "draft_ready", review_status: "pending_review" });
let current;
beforeEach(() => { jest.clearAllMocks(); current = job("photo"); api.get.mockImplementation(async (url) => ({ data: url.includes("usage-policy") ? {} : { jobs: [current] } })); api.post.mockRejectedValue(new Error("response lost")); });
async function open() { render(<AiAutomation />); await screen.findByTestId("ai-draft-inventory-edit-quantity-observed-0"); }
async function submit() { fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed")); fireEvent.click(screen.getByTestId("ai-draft-official-save-checkbox-observed")); fireEvent.click(screen.getByTestId("ai-draft-official-save-confirm-submit-observed")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); }

test("saved raw photo shows observed hay2 while new stock and storage default unknown", async () => {
  await open(); expect(screen.getByText("Observed in photo — not total stock")).toBeInTheDocument();
  expect(screen.getByTestId("ai-inventory-observation-observed-1")).toHaveTextContent("2 bales");
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-1")).toHaveValue("");
  expect(screen.getByTestId("ai-draft-inventory-edit-storage_location-observed-1")).toHaveValue("");
  expect(screen.getByTestId("ai-inventory-observation-observed-2")).toHaveTextContent("Contents and quantity unknown");
  await submit(); expect(api.post.mock.calls[0][1].items).toHaveLength(3);
  expect(api.post.mock.calls[0][1].items.every((x) => x.quantity === null && x.storage_location === null)).toBe(true);
  expect(current.draft_result.draft_inventory_candidates[1].quantity).toBe(2);
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-1")).toHaveValue("");
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-1")).toBeDisabled();
});
test("receipt purchase is retained separately and explicit zero current quantity is confirmed", async () => {
  current = job("pdf"); await open(); expect(screen.getByTestId("ai-inventory-observation-observed-0")).toHaveTextContent("Purchased quantity: 1");
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-0"), { target: { value: "0" } });
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed"));
  expect(screen.queryByTestId("ai-draft-official-save-confirm-submit-observed")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("ai-current-quantity-ack-observed-0")); await submit();
  expect(api.post.mock.calls[0][1].items[0].quantity).toBe(0);
  // FF-05-R007: the server saves a current quantity from a receipt or photo only when the reviewer says they counted it.
  expect(api.post.mock.calls[0][1].items[0].current_quantity_verified).toBe(true);
  expect(current.draft_result.line_items[0].quantity).toBe(1);
});
test("restored private quantity remains visible and needs review without rewriting exact pending save", async () => {
  await open(); const pending = { lane: "inventory_supply", items: [{ name: "Previously reviewed", quantity: 7, storage_location: "Old shelf" }], expected_output_version: current.output_version, idempotency_key: "original-known-save" };
  act(() => mockReview.onRestore({ candidateEdits: { 0: { quantity: "7", storage_location: "Old shelf" } }, candidateDisposition: {}, pendingSave: pending }));
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-0")).toHaveValue("7");
  await submit(); expect(api.post.mock.calls[0][1]).toEqual(pending);
});
test("restored nonpending private edits require acknowledgment and survive the new defaults", async () => {
  await open(); act(() => mockReview.onRestore({ candidateEdits: { 0: { quantity: "4", storage_location: "Reviewed rack" } }, candidateDisposition: {}, pendingSave: null }));
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-0")).toHaveValue("4");
  expect(screen.getByTestId("ai-current-quantity-ack-observed-0")).not.toBeChecked();
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed")); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("ai-current-quantity-ack-observed-0")); await submit();
  expect(api.post.mock.calls[0][1].items[0]).toMatchObject({ quantity: 4, storage_location: "Reviewed rack" });
  expect(api.post.mock.calls[0][1].items[0].current_quantity_verified).toBe(true);
});

test("Mark reviewed shows local feedback without acknowledging current stock or saving", async () => {
  await open();
  const badge = screen.getByTestId("ai-draft-inventory-candidate-disposition-observed-1");
  expect(badge).toHaveTextContent("needs review");
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-1"), { target: { value: "7" } });
  fireEvent.click(screen.getByTestId("ai-draft-inventory-mark-reviewed-observed-1"));
  expect(badge).toHaveTextContent("Reviewed locally");
  expect(current.draft_result.draft_inventory_candidates[1].review_status).toBe("needs_review");
  expect(screen.getByTestId("ai-current-quantity-ack-observed-1")).not.toBeChecked();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed"));
  expect(toast.error).toHaveBeenCalledWith("Verify each entered current quantity before confirming. Leave unknown stock blank.");
  expect(screen.queryByTestId("ai-draft-official-save-confirm-observed")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("ai-current-quantity-ack-observed-1"));
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-observed")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("ai-draft-inventory-mark-duplicate-observed-1"));
  expect(badge).toHaveTextContent("Possible duplicate");
  fireEvent.click(screen.getByTestId("ai-draft-inventory-mark-rejected-observed-1"));
  expect(badge).toHaveTextContent("Rejected locally");
});

test("restored local review is displayed without changing the saved private fields", async () => {
  await open();
  act(() => mockReview.onRestore({ candidateEdits: { 1: { quantity: "7", storage_location: "Reviewed rack" } }, candidateDisposition: { 1: "locally_reviewed" }, pendingSave: null }));
  expect(screen.getByTestId("ai-draft-inventory-candidate-disposition-observed-1")).toHaveTextContent("Reviewed locally");
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-1")).toHaveValue("7");
  expect(screen.getByTestId("ai-draft-inventory-edit-storage_location-observed-1")).toHaveValue("Reviewed rack");
  expect(screen.getByTestId("ai-current-quantity-ack-observed-1")).not.toBeChecked();
  expect(api.post).not.toHaveBeenCalled();
});

test("officially saved source candidates keep their read-only source label", async () => {
  current = { ...current, review_status: "official_saved", save_receipt: { id: "existing-receipt", saved_records: [] } };
  await open();
  act(() => mockReview.onRestore({ candidateEdits: {}, candidateDisposition: { 1: "locally_reviewed" }, pendingSave: null }));
  expect(screen.getByTestId("ai-draft-inventory-candidate-disposition-observed-1")).toHaveTextContent("Source candidate");
  expect(screen.getByTestId("ai-draft-inventory-mark-reviewed-observed-1")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});


test.each([
  ["item_name", "Reviewed hay"], ["category", "Reviewed feed"],
  ["quantity", "7"], ["storage_location", "Verified shelf"],
])("editing %s invalidates only local review and its confirmation", async (field, value) => {
  await open();
  const badge = screen.getByTestId("ai-draft-inventory-candidate-disposition-observed-1");
  const confidence = screen.getByTestId("ai-draft-inventory-candidate-confidence-observed-1").textContent;
  fireEvent.click(screen.getByTestId("ai-draft-inventory-mark-reviewed-observed-1"));
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-observed")).toBeInTheDocument();
  fireEvent.change(screen.getByTestId(`ai-draft-inventory-edit-${field}-observed-1`), { target: { value } });
  expect(badge).toHaveTextContent("needs review");
  expect(badge).not.toHaveTextContent("Reviewed locally");
  expect(mockReview.value.candidateDisposition[1]).toBeUndefined();
  expect(mockReview.value.candidateEdits[1][field]).toBe(value);
  expect(screen.queryByTestId("ai-draft-official-save-confirm-observed")).not.toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-inventory-candidate-confidence-observed-1")).toHaveTextContent(confidence);
  expect(current.draft_result.draft_inventory_candidates[1].review_status).toBe("needs_review");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("ai-draft-inventory-mark-reviewed-observed-1"));
  expect(badge).toHaveTextContent("Reviewed locally");
});

test.each([["rejected", "Rejected locally"], ["duplicate", "Possible duplicate"]])("editing keeps %s exclusion explicit", async (disposition, label) => {
  await open();
  fireEvent.click(screen.getByTestId(`ai-draft-inventory-mark-${disposition}-observed-1`));
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-item_name-observed-1"), { target: { value: "Changed excluded candidate" } });
  expect(screen.getByTestId("ai-draft-inventory-candidate-disposition-observed-1")).toHaveTextContent(label);
  expect(mockReview.value.candidateDisposition[1]).toBe(disposition);
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed"));
  expect(screen.getByTestId("ai-save-confirm-items-observed")).not.toHaveTextContent("Changed excluded candidate");
  expect(api.post).not.toHaveBeenCalled();
});
