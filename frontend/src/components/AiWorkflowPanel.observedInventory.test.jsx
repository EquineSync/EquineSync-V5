import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import observations from "../testFixtures/aiUploadObservations.json";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockRecovery;
const mockPreserve = jest.fn(); const mockComplete = jest.fn();
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => { mockRecovery = options; return { ready: true, status: "saved", preserve: mockPreserve, complete: mockComplete, guardLeave: (fn) => fn() }; } }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => <p>Private recovery available</p> }));
const deferred = () => { let resolve; let reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const unit = (id, state = "reviewed", lane = "inventory_supply") => ({ id, source_slot_id: "source1", job_id: "job1", output_version: "output1", version: `version-${id}`, lane, fields: { name: id, quantity: null, category: "feed", review_status: state }, state, receipt: null, capabilities: { can_review: true, can_confirm: state === "reviewed", can_cancel: true } });
const source = (extra = {}) => ({ id: "source1", client_id: "client1", label: "Feed room", source_type: "photo_inventory", version: "source-v1", state: "empty", attempt_count: 0, cleanup: { status: "not_applicable" }, capabilities: { can_generate: true, can_cancel: true }, ...extra });
const workflow = (extra = {}) => ({ id: "w1", title: "Barn transition", revision: 1, state: "needs_review", sources: [source()], units: [unit("A"), unit("B")], commands: [], capabilities: { can_review: true, can_confirm: true }, limits: {}, ...extra });
const result = (body, w, state = "completed") => ({ data: { workflow: w, command: { request_id: body.request_id, action: body.action || "create", state, outcomes: [] } } });
let current;
async function open() { render(<AiWorkflowPanel />); fireEvent.click(screen.getByText("Open private workflows")); fireEvent.click(await screen.findByRole("button", { name: /Open Barn transition/ })); await screen.findByRole("heading", { name: "Barn transition" }); }
function select(name) { fireEvent.click(screen.getByLabelText(`Select ${name} for official save`)); }
function confirm() { fireEvent.click(screen.getByText("Review selected items")); fireEvent.click(screen.getByLabelText(/I reviewed these exact items/)); fireEvent.click(screen.getByText("Confirm selected official saves")); }
beforeEach(() => { jest.clearAllMocks(); current = workflow(); mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); api.get.mockImplementation(async (path) => path === "/ai/workflows" ? { data: { workflows: [current] } } : { data: { workflow: current } }); api.post.mockImplementation(async (_path, body) => result(body, { ...current, revision: current.revision + 1 })); });


function fromObserved(kind = "photo", index = 1, state = "needs_review") {
  const raw = observations[kind]; const candidate = raw.draft_result.draft_inventory_candidates[index];
  return workflow({ sources: [source({ source_type: raw.source_type, job: { draft_result: raw.draft_result } })], units: [{ ...unit("A", state), source_item_index: index, fields: { ...candidate, name: candidate.item_name } }] });
}
const qty = () => screen.getByLabelText("Current quantity (blank means unknown)");
const storage = () => screen.getByLabelText("Confirmed storage (blank means unknown)");
const ack = () => screen.getByLabelText("I verified this current quantity; it is not inferred from the source.");
const saveReview = () => fireEvent.click(screen.getByText(/Save private review for/));
test("raw photo observation is visible while fresh current stock and actual storage remain unknown", async () => {
  current = fromObserved(); await open();
  expect(screen.getByTestId("workflow-observation-A")).toHaveTextContent("Observed in photo (not total stock): 2 bales");
  expect(qty()).toHaveValue(""); expect(storage()).toHaveValue("");
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Reviewed hay" } }); saveReview();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload.items[0].fields).toMatchObject({ name: "Reviewed hay", quantity: null, storage_location: null });
  expect(current.sources[0].job.draft_result.draft_inventory_candidates[1].quantity).toBe(2);
});
test("purchase quantity remains separate from explicitly verified zero stock", async () => {
  current = fromObserved("pdf", 0); await open();
  expect(screen.getByTestId("workflow-observation-A")).toHaveTextContent("Purchased quantity: 1");
  fireEvent.change(qty(), { target: { value: "0" } }); saveReview(); expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("Verify this current quantity");
  fireEvent.click(ack()); saveReview(); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload.items[0].fields.quantity).toBe(0);
  expect(current.sources[0].job.draft_result.line_items[0].quantity).toBe(1);
});
test("recovered private input stays intact but its verification does not survive restore", async () => {
  current = fromObserved(); await open();
  const saved = { ...mockRecovery.value, edits: { A: { version: "version-A", fields: { ...current.units[0].fields, quantity: "7", storage_location: "Verified rack" } } } };
  act(() => mockRecovery.onRestore(saved)); expect(qty()).toHaveValue("7"); expect(storage()).toHaveValue("Verified rack"); expect(ack()).not.toBeChecked();
  saveReview(); expect(api.post).not.toHaveBeenCalled(); fireEvent.click(ack());
  act(() => mockRecovery.onRestore(saved)); expect(ack()).not.toBeChecked(); saveReview(); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(ack()); saveReview(); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload.items[0].fields).toMatchObject({ quantity: 7, storage_location: "Verified rack" });
});
test("pending review retains exact quantity body and uses receipt GET only after restore", async () => {
  current = fromObserved(); await open();
  const body = { request_id: "prior-quantity-review", action: "review_units", payload: { items: [{ unit_id: "A", expected_unit_version: "version-A", lane: "inventory_supply", fields: { name: "Hay", quantity: 7, storage_location: "Prior rack", review_status: "corrected" } }] } };
  const attempt = { request_id: body.request_id, action: body.action, workflow_id: "w1", body };
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, attempts: { "review:A": attempt }, edits: { A: { version: "version-A", fields: body.payload.items[0].fields } } }));
  expect(qty()).toHaveValue("7"); expect(qty()).toBeDisabled();
  api.get.mockRejectedValueOnce({ response: { status: 404 } }); fireEvent.click(screen.getByText("Check review units receipt")); await screen.findByText(/original receipt is unavailable/);
  expect(mockRecovery.value.attempts["review:A"].body).toEqual(body); expect(api.post).not.toHaveBeenCalled();
  api.get.mockResolvedValueOnce(result(body, fromObserved("photo", 1, "reviewed"))); fireEvent.click(screen.getByText("Check review units receipt"));
  await waitFor(() => expect(mockRecovery.value.attempts).toEqual({})); expect(api.post).not.toHaveBeenCalled();
});
test("previously reviewed server quantity and exact pending confirmation are not defaulted away", async () => {
  current = fromObserved("photo", 1, "reviewed"); current.units[0].fields.quantity = 7; current.units[0].fields.storage_location = "Reviewed rack"; await open();
  expect(qty()).toHaveValue("7"); expect(storage()).toHaveValue("Reviewed rack"); expect(screen.queryByLabelText(/I verified this current quantity/)).not.toBeInTheDocument();
  api.post.mockRejectedValueOnce(new Error("lost")); select(current.units[0].fields.name); confirm(); await screen.findByText(/outcome could not be confirmed/);
  const body = api.post.mock.calls[0][1]; const saved = JSON.parse(JSON.stringify(mockRecovery.value)); act(() => mockRecovery.onRestore(saved));
  api.get.mockRejectedValueOnce({ response: { status: 404 } }); fireEvent.click(screen.getByText("Check confirm receipt")); await screen.findByText(/original receipt is unavailable/);
  expect(mockRecovery.value.attempts.confirm.body).toEqual(body); expect(api.post).toHaveBeenCalledTimes(1);
});

test("source observations use the coordinator's filtered candidate index", async () => {
  current = fromObserved();
  current.sources[0].job = { draft_result: { ...current.sources[0].job.draft_result, draft_inventory_candidates: [null, ...current.sources[0].job.draft_result.draft_inventory_candidates] } };
  await open();
  expect(screen.getByTestId("workflow-observation-A")).toHaveTextContent("Observed in photo (not total stock): 2 bales");
  expect(screen.getByTestId("workflow-observation-A")).not.toHaveTextContent("1 piece");
  expect(qty()).toHaveValue("");
});
