import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (x) => x }));
const mockRecoveryPreserve = jest.fn(async () => true);
const mockRecoveryComplete = jest.fn(async () => true);
let mockIntakeOptions;
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  if (options.adapter === "ai_intake") mockIntakeOptions = options;
  return { status: "ready", ready: true, preserve: mockRecoveryPreserve, update: async () => true, complete: mockRecoveryComplete, guardLeave: (action) => action() };
} }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

const job = {
  id: "draft-1", source_type: "photo_inventory", status: "draft_ready", review_status: "pending_review",
  output_version: "a".repeat(64), draft_only: true, review_required: true,
  draft_result: { draft_inventory_candidates: [{ item_name: "Feed", quantity: 2, unit: "bags", category: "feed", storage_location: "Shelf A" }] },
};
let currentJob;
beforeEach(() => {
  jest.clearAllMocks();
  mockRecoveryPreserve.mockImplementation(async () => true);
  mockIntakeOptions = null;
  mockUser = undefined;
  mockRecoveryComplete.mockResolvedValue(true);
  currentJob = { ...job };
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("usage-policy") ? {} : { jobs: [currentJob] } }));
});

async function confirm() {
  await userEvent.click(await screen.findByTestId("ai-draft-official-save-open-inventory-draft-1"));
  const button = screen.getByTestId("ai-draft-official-save-confirm-submit-draft-1");
  expect(button).toBeDisabled();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-checkbox-draft-1"));
  return button;
}

test("confirmation freezes reviewed values and retries the exact request after an uncertain response", async () => {
  api.post.mockRejectedValueOnce(new Error("Response lost"))
    .mockImplementationOnce(async () => {
      currentJob = { ...job, review_status: "official_saved", save_receipt: { saved_count: 1 } };
      return { data: { job: currentJob, saved_records: [{ id: "inventory-1" }] } };
    });
  render(<AiAutomation />);
  const item = await screen.findByTestId("ai-draft-inventory-edit-item_name-draft-1-0");
  await userEvent.clear(item);
  await userEvent.type(item, "Reviewed feed");
  await userEvent.type(screen.getByTestId("ai-draft-inventory-edit-quantity-draft-1-0"), "2");
  await userEvent.type(screen.getByTestId("ai-draft-inventory-edit-storage_location-draft-1-0"), "Shelf A");
  await userEvent.click(screen.getByTestId("ai-current-quantity-ack-draft-1-0"));
  const button = await confirm();
  expect(screen.getByTestId("ai-save-confirm-items-draft-1")).toHaveTextContent("Reviewed feed · 2 bags · Shelf A");
  await userEvent.click(button);
  expect(await screen.findByRole("alert")).toHaveTextContent("Retry this same request");
  expect(item).toBeDisabled();
  expect(screen.getByTestId("ai-draft-reject-draft-1")).toBeDisabled();
  const payload = api.post.mock.calls[0][1];
  expect(payload.expected_output_version).toBe(job.output_version);
  expect(payload.idempotency_key.length).toBeGreaterThanOrEqual(8);
  expect(payload.items[0].name).toBe("Reviewed feed");
  await userEvent.click(button);
  await screen.findByTestId("ai-save-receipt-draft-1");
  expect(api.post.mock.calls[1][1]).toEqual(payload);
  expect(screen.queryByTestId("ai-draft-official-save-panel-draft-1")).not.toBeInTheDocument();
});

test("changing an item invalidates its earlier checked confirmation", async () => {
  render(<AiAutomation />);
  await confirm();
  await userEvent.type(screen.getByTestId("ai-draft-inventory-edit-quantity-draft-1-0"), "3");
  expect(screen.queryByTestId("ai-draft-official-save-confirm-draft-1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-draft-1"));
  expect(screen.queryByTestId("ai-draft-official-save-confirm-submit-draft-1")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("ai-current-quantity-ack-draft-1-0"));
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-draft-1"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-submit-draft-1")).toBeDisabled();
});

test("stale approval is refused and refresh does not silently adopt old edits", async () => {
  api.post.mockImplementation(async () => {
    currentJob = { ...job, output_version: "b".repeat(64), draft_result: { draft_inventory_candidates: [{ item_name: "Replacement draft", quantity: 1 }] } };
    throw { response: { status: 409, data: { detail: "Draft changed. Review again." } } };
  });
  render(<AiAutomation />);
  const field = await screen.findByTestId("ai-draft-inventory-edit-item_name-draft-1-0");
  await userEvent.type(field, " old correction");
  await userEvent.click(await confirm());
  await waitFor(() => expect(screen.getByTestId("ai-draft-inventory-edit-item_name-draft-1-0")).toHaveValue("Replacement draft"));
  expect(screen.queryByTestId("ai-draft-official-save-confirm-draft-1")).not.toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Draft changed");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("accept without saving and reject are bound to the displayed version", async () => {
  api.post.mockResolvedValue({ data: {} });
  render(<AiAutomation />);
  await userEvent.click(await screen.findByTestId("ai-draft-reviewed-draft-1"));
  expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/draft-1/review", {
    action: "approved_no_save", note: null, expected_output_version: job.output_version,
  });
});

test("unknown quantity and zero confidence are preserved in the official payload", async () => {
  currentJob = { ...job, draft_result: { confidence: null, draft_inventory_candidates: [{ item_name: "Feed", quantity: null, confidence: 0 }] } };
  api.post.mockRejectedValue(new Error("Response lost"));
  render(<AiAutomation />);
  await userEvent.click(await confirm());
  const payload = api.post.mock.calls[0][1];
  expect(payload.items[0].quantity).toBeNull();
  expect(payload.items[0].source_confidence).toBe(0);
  expect(screen.queryByText("0%")).not.toBeInTheDocument();
});

test("refresh after an uncertain save unlocks a changed version for fresh review", async () => {
  api.post.mockRejectedValue(new Error("Lost response"));
  render(<AiAutomation />);
  await userEvent.click(await confirm());
  await screen.findByRole("alert");
  expect(screen.getByTestId("ai-draft-inventory-edit-item_name-draft-1-0")).toBeDisabled();
  currentJob = { ...job, output_version: "c".repeat(64) };
  await userEvent.click(screen.getByTestId("ai-draft-refresh"));
  await waitFor(() => expect(screen.getByTestId("ai-draft-inventory-edit-item_name-draft-1-0")).toBeEnabled());
  await userEvent.click(await confirm());
  expect(api.post.mock.calls[1][1].expected_output_version).toBe(currentJob.output_version);
  expect(api.post.mock.calls[1][1].idempotency_key).not.toBe(api.post.mock.calls[0][1].idempotency_key);
});

test("historical partial saves show reconciliation instead of offering another save or rejection", async () => {
  currentJob = { ...job, save_reconciliation: {
    message: "Existing official records need reconciliation before this draft can be changed.",
    existing_records: [{ id: "legacy-row", name: "Previously saved feed" }],
  } };
  render(<AiAutomation />);
  expect(await screen.findByTestId("ai-save-reconciliation-draft-1")).toHaveTextContent("Previously saved feed");
  expect(screen.queryByTestId("ai-draft-official-save-panel-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-reject-draft-1")).not.toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-inventory-edit-item_name-draft-1-0")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("an unknown review status never claims completed review", async () => {
  currentJob = { ...job, review_status: null };
  render(<AiAutomation />);
  expect(await screen.findByText("Unavailable")).toBeInTheDocument();
  expect(screen.queryByText("Completed")).not.toBeInTheDocument();
});

test("official save never starts if protected preservation fails", async () => {
  mockRecoveryPreserve.mockRejectedValue(new Error("Private recovery unavailable"));
  render(<AiAutomation />);
  await userEvent.click(await confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent("not submitted");
  expect(api.post).not.toHaveBeenCalled();
});

async function submitLostExtraction() {
  api.post.mockRejectedValue(new Error("Lost extraction response"));
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-source-text");
  await userEvent.type(screen.getByTestId("ai-draft-source-text"), "Synthetic source for private review");
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(screen.getByTestId("ai-draft-create")).toHaveTextContent("Check extraction"));
  return api.post.mock.calls.find(([url]) => url === "/ai/draft-jobs")[1];
}

test("lost extraction response is reconciled by receipt with zero repeated paid commands", async () => {
  const payload = await submitLostExtraction();
  expect(payload.idempotency_key).toEqual(expect.any(String));
  expect(mockRecoveryPreserve).toHaveBeenCalledWith(expect.objectContaining({
    pendingCreate: expect.objectContaining({ request_id: payload.idempotency_key, state: "unknown" }),
  }));
  expect(screen.getByTestId("ai-draft-source-text")).toBeDisabled();
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { job: currentJob } : url.includes("usage-policy") ? {} : { jobs: [currentJob] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(screen.getByTestId("ai-draft-source-text")).toHaveValue(""));
  expect(api.get).toHaveBeenCalledWith(`/ai/draft-jobs/create-receipts/${encodeURIComponent(payload.idempotency_key)}`);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("ai-draft-create")).toHaveTextContent("Create draft extraction");
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-draft-1"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-submit-draft-1")).toBeDisabled();
});

test.each(["missing", "running"])("%s extraction receipt retains source and never resubmits", async (state) => {
  await submitLostExtraction();
  api.get.mockImplementation((url) => url.includes("create-receipts")
    ? state === "missing" ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: { job: { id: "running-job", status: "running" } } })
    : Promise.resolve({ data: { jobs: [currentJob] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await screen.findByText(state === "missing" ? /original request may still arrive/ : /final result is not available/);
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue("Synthetic source for private review");
  expect(screen.getByTestId("ai-draft-source-text")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("recorded failed extraction retains source and requires an explicit new request", async () => {
  const first = await submitLostExtraction();
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { job: { id: "failed-job", status: "extraction_failed" } } : { jobs: [currentJob] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await screen.findByText(/Creating another extraction is a new request/);
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue(first.source_text);
  expect(screen.getByTestId("ai-draft-source-text")).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(mockRecoveryPreserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingCreate: null, sourceText: first.source_text }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].idempotency_key).not.toBe(first.idempotency_key);
});

test("restored legacy extraction without receipt identity stays held", async () => {
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-source-text");
  act(() => mockIntakeOptions.onRestore({ sourceText: "Legacy private source", pendingCreate: { state: "unknown" } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await screen.findByText(/older request has no receipt identifier/);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue("Legacy private source");
});

test("intake does not submit paid extraction when private preservation fails", async () => {
  mockRecoveryPreserve.mockRejectedValue(new Error("Private storage unavailable"));
  render(<AiAutomation />);
  await userEvent.type(await screen.findByTestId("ai-draft-source-text"), "Keep this input");
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(mockRecoveryPreserve).toHaveBeenCalled());
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue("Keep this input");
});

test.each(["lock", "account", "barn"])("a deferred extraction after %s change cannot complete or restore another context", async (kind) => {
  let resolve;
  mockUser = { id: "author", barn_id: "barn", role: "trainer" };
  api.post.mockReturnValue(new Promise((done) => { resolve = done; }));
  const view = render(<AiAutomation />);
  await userEvent.type(await screen.findByTestId("ai-draft-source-text"), "Private original source");
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  if (kind === "lock") act(() => mockIntakeOptions.onLock());
  else {
    mockUser = { ...mockUser, ...(kind === "account" ? { id: "other-author" } : { barn_id: "other-barn" }) };
    view.rerender(<AiAutomation />);
  }
  await act(async () => { resolve({ data: { job: currentJob } }); });
  expect(mockRecoveryComplete).not.toHaveBeenCalled();
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue("");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("deferred extraction receipt after lock cannot complete a recovery session", async () => {
  await submitLostExtraction();
  let resolve;
  api.get.mockImplementation((url) => url.includes("create-receipts") ? new Promise((done) => { resolve = done; }) : Promise.resolve({ data: { jobs: [] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  act(() => mockIntakeOptions.onLock());
  await act(async () => { resolve({ data: { job: currentJob } }); });
  expect(mockRecoveryComplete).not.toHaveBeenCalled();
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue("");
});

test("official save response after lock does not complete or restore private review", async () => {
  let resolve;
  api.post.mockReturnValue(new Promise((done) => { resolve = done; }));
  render(<AiAutomation />);
  await userEvent.click(await confirm());
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  act(() => mockIntakeOptions.onLock());
  await act(async () => { resolve({ data: { job: { ...job, review_status: "official_saved" } } }); });
  expect(mockRecoveryComplete).not.toHaveBeenCalled();
  expect(screen.queryByTestId("ai-draft-job-draft-1")).not.toBeInTheDocument();
});

test("backend upload budget refusal preserves private inputs and never uploads or starts extraction", async () => {
  const { toast } = require("sonner");
  const originalFetch = global.fetch;
  global.fetch = jest.fn();
  api.post.mockRejectedValue({ response: { status: 429, data: { detail: "Daily AI source processing budget reached" } } });
  try {
    render(<AiAutomation />);
    const input = await screen.findByTestId("ai-draft-file");
    const file = new File(["synthetic bytes"], "synthetic.png", { type: "image/png" });
    await userEvent.upload(input, file);
    await userEvent.clear(screen.getByTestId("ai-draft-prompt"));
    await userEvent.type(screen.getByTestId("ai-draft-prompt"), "Keep this review instruction");
    await userEvent.click(screen.getByTestId("ai-draft-create"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Daily AI source processing budget reached"));
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][0]).toBe("/ai/draft-jobs/upload-intents");
    expect(global.fetch).not.toHaveBeenCalled();
    expect(input.files[0]).toBe(file);
    expect(screen.getByTestId("ai-draft-prompt")).toHaveValue("Keep this review instruction");
    expect(mockRecoveryPreserve).toHaveBeenCalled();
    expect(mockRecoveryComplete).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  } finally { global.fetch = originalFetch; }
});

test("final image budget refusal preserves a confirmed source without claiming an extraction", async () => {
  const { toast } = require("sonner");
  api.post.mockRejectedValue({ response: { status: 429, data: { detail: "Daily AI estimated token budget reached" } } });
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-file");
  act(() => mockIntakeOptions.onRestore({ sourceType: "photo_inventory", prompt: "Retain this source", attachment: { source_id: "confirmed-image", status: "confirmed", name: "synthetic.png", type: "image/png", size: 100 } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Daily AI estimated token budget reached"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/ai/draft-jobs");
  expect(api.post.mock.calls[0][1].source_id).toBe("confirmed-image");
  expect(mockIntakeOptions.value.attachment.source_id).toBe("confirmed-image");
  expect(mockIntakeOptions.value.pendingCreate).toBeNull();
  expect(screen.getByTestId("ai-draft-prompt")).toHaveValue("Retain this source");
  expect(mockRecoveryComplete).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
});

test.each([400, 429])("keyed image admission %s keeps the exact request and reconciles by GET only", async (status) => {
  const message = "This image attempt stopped before extraction. Check the retained request receipt before retrying.";
  api.post.mockRejectedValue({ response: { status, data: { detail: { code: "image_admission_requires_reconciliation", message, provider_started_by_this_attempt: false } } } });
  const view = render(<AiAutomation />);
  await screen.findByTestId("ai-draft-file");
  act(() => mockIntakeOptions.onRestore({ sourceType: "photo_inventory", prompt: "Keep exact image review", attachment: { source_id: "confirmed-image", status: "confirmed", name: "synthetic.png", type: "image/png", size: 100 } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(screen.getByTestId("ai-draft-create")).toHaveTextContent("Check extraction"));
  const pending = mockIntakeOptions.value.pendingCreate;
  expect(pending.request_id).toBe(api.post.mock.calls[0][1].idempotency_key);
  expect(pending.source_id).toBe("confirmed-image");
  expect(mockIntakeOptions.value.attachment.source_id).toBe("confirmed-image");
  expect(screen.getByTestId("ai-draft-prompt")).toHaveValue("Keep exact image review");
  expect(screen.getByTestId("ai-draft-prompt")).toBeDisabled();
  const saved = JSON.parse(JSON.stringify(mockIntakeOptions.value));
  view.unmount();
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-file");
  act(() => mockIntakeOptions.onRestore(saved));
  expect(mockIntakeOptions.value.pendingCreate.request_id).toBe(pending.request_id);
  expect(mockIntakeOptions.value.attachment.source_id).toBe("confirmed-image");
  expect(screen.getByTestId("ai-draft-prompt")).toHaveValue("Keep exact image review");
  api.get.mockImplementation((url) => url.includes("create-receipts/") ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: { jobs: [] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`/ai/draft-jobs/create-receipts/${pending.request_id}`));
  expect(mockIntakeOptions.value.pendingCreate.request_id).toBe(pending.request_id);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(mockRecoveryComplete).not.toHaveBeenCalled();
  // The same held request can later discover a concurrent winner, without POST.
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts/") ? { job: currentJob } : { jobs: [currentJob] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(mockRecoveryComplete).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
});


test("provider timeout receipt holds the original source and request across reload with GET-only checks", async () => {
  api.post.mockRejectedValue({ response: { status: 502, data: { detail: { code: "provider_outcome_unknown", message: "The provider outcome is unknown." } } } });
  const view = render(<AiAutomation />);
  await screen.findByTestId("ai-draft-source-text");
  await userEvent.type(screen.getByTestId("ai-draft-source-text"), "Private source whose provider outcome is unknown");
  await userEvent.clear(screen.getByTestId("ai-draft-prompt"));
  await userEvent.type(screen.getByTestId("ai-draft-prompt"), "Retain this exact review instruction");
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(screen.getByTestId("ai-draft-create")).toHaveTextContent("Check extraction"));
  const first = api.post.mock.calls[0][1];
  const saved = JSON.parse(JSON.stringify(mockIntakeOptions.value));
  expect(saved.pendingCreate.request_id).toBe(first.idempotency_key);
  expect(saved.sourceText).toBe(first.source_text);
  expect(saved.prompt).toBe(first.prompt);
  view.unmount();
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-source-text");
  act(() => mockIntakeOptions.onRestore(saved));
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts/") ? {
    job: { id: "unknown-job", status: "extraction_outcome_unknown", error_code: "provider_outcome_unknown", draft_result: null },
  } : { jobs: [] } }));
  for (let i = 0; i < 2; i += 1) {
    await userEvent.click(screen.getByTestId("ai-draft-create"));
    await screen.findByText(/provider may have accepted this request, but its outcome is unknown/);
    expect(api.get).toHaveBeenCalledWith(`/ai/draft-jobs/create-receipts/${first.idempotency_key}`);
    expect(mockIntakeOptions.value.pendingCreate.request_id).toBe(first.idempotency_key);
    expect(screen.getByTestId("ai-draft-source-text")).toHaveValue(first.source_text);
    expect(screen.getByTestId("ai-draft-source-text")).toBeDisabled();
    expect(screen.getByTestId("ai-draft-prompt")).toHaveValue(first.prompt);
    expect(screen.getByTestId("ai-draft-prompt")).toBeDisabled();
  }
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(mockRecoveryComplete).not.toHaveBeenCalled();
  expect(screen.getByTestId("ai-draft-create")).toHaveTextContent("Check extraction");
});


test.each([
  ["provider_refused", "The provider declined to prepare this suggestion."],
  ["provider_incomplete", "The provider returned an incomplete suggestion."],
  ["provider_output_invalid", "The returned suggestion could not be validated."],
])("failure classification %s survives receipt reconciliation without another POST", async (failure_category, copy) => {
  const first = await submitLostExtraction();
  currentJob = { ...job, status: "extraction_failed", draft_result: null, error_code: "extractor_failed", failure_category };
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { job: currentJob } : { jobs: [currentJob] } }));
  await userEvent.click(screen.getByTestId("ai-draft-create"));
  await waitFor(() => expect(screen.getByTestId("ai-extraction-failure-draft-1")).toHaveTextContent(copy));
  expect(screen.getByTestId("ai-extraction-failure-draft-1")).toHaveTextContent(/manual/i);
  expect(screen.getByTestId("ai-draft-source-text")).toHaveValue(first.source_text);
  expect(screen.queryByTestId("ai-draft-reviewed-draft-1")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("ai-draft-stat-pending")).getByText("0")).toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-expanded-photo-inventory-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-structured-review-draft-1")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("ai-draft-job-draft-1")).queryByText("Pending review")).not.toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-job-draft-1")).toHaveTextContent("Review: Unavailable");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(mockRecoveryPreserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingCreate: null }));
});

test("failure classification ignores unknown code and uses safe legacy guidance", async () => {
  currentJob = { ...job, status: "extraction_failed", draft_result: null, failure_category: "private-provider-text-sentinel" };
  render(<AiAutomation />);
  const failure = await screen.findByTestId("ai-extraction-failure-draft-1");
  expect(failure).toHaveTextContent("The recorded extraction failed.");
  expect(document.body).not.toHaveTextContent("private-provider-text-sentinel");
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["running", null],
  ["extraction_outcome_unknown", null],
  ["running", job.draft_result],
  ["extraction_outcome_unknown", job.draft_result],
])("%s does not advertise pending review or empty summaries, even with stale output %p", async (status, draft_result) => {
  currentJob = { ...job, status, draft_result };
  render(<AiAutomation />);
  const card = await screen.findByTestId("ai-draft-job-draft-1");
  expect(within(screen.getByTestId("ai-draft-stat-pending")).getByText("0")).toBeInTheDocument();
  expect(within(card).queryByText("Pending review")).not.toBeInTheDocument();
  expect(card).toHaveTextContent("Review: Awaiting outcome");
  expect(screen.queryByTestId("ai-draft-expanded-photo-inventory-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-structured-review-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-official-save-panel-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-reviewed-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-inventory-edit-item_name-draft-1-0")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("mixed queue pending count includes usable output and excludes failed or unknown extraction", async () => {
  const jobs = [job,
    { ...job, id: "failed", status: "extraction_failed", draft_result: null },
    { ...job, id: "unknown", status: "extraction_outcome_unknown", draft_result: null },
  ];
  api.get.mockImplementation(async url => ({ data: url.includes("usage-policy") ? {} : { jobs } }));
  render(<AiAutomation />);
  await screen.findByTestId("ai-draft-job-unknown");
  expect(within(screen.getByTestId("ai-draft-stat-pending")).getByText("1")).toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-structured-review-draft-1")).toHaveTextContent("Review required before saving");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["draft_ready", "draft_needs_manual_review"])("usable %s output retains its review summary and pending count", async status => {
  currentJob = { ...job, status };
  render(<AiAutomation />);
  expect(await screen.findByTestId("ai-draft-expanded-photo-inventory-draft-1")).toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-structured-review-draft-1")).toHaveTextContent("Review required before saving");
  expect(within(screen.getByTestId("ai-draft-stat-pending")).getByText("1")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("failed current extraction leaves private historical suggestions readable without offering confirmation", async () => {
  mockUser = { id: "author", role: "barn_manager", barn_id: "barn-a" };
  currentJob = { ...job, status: "extraction_failed", draft_result: null };
  const historical = { draft_id: "old-private", record_id: job.id, source_version: "b".repeat(64),
    current_source_version: job.output_version, historical: true, read_only: true, unconfirmed: true };
  api.get.mockImplementation(async url => {
    if (url === "/recovery-drafts") return { data: { drafts: [historical], has_more: false } };
    if (url === "/recovery-drafts/old-private/ai-history") return { data: { ...historical,
      original_output_available: true, original_output: { draft_result: { review_summary: "Retained usable suggestion" } },
      private_input: { candidateEdits: { 0: { item_name: "Private earlier edit" } }, reviewNote: "Unconfirmed historical note" } } };
    return { data: url.includes("usage-policy") ? {} : { jobs: [currentJob] } };
  });
  render(<AiAutomation />);
  const history = await screen.findByTestId("ai-history-old-private");
  await userEvent.click(within(history).getByRole("button", { name: "View historical unconfirmed draft" }));
  expect(await within(history).findByText("Retained usable suggestion")).toBeInTheDocument();
  expect(within(history).getByText("Private earlier edit")).toBeInTheDocument();
  expect(history).toHaveTextContent("Read only.");
  expect(screen.queryByTestId("ai-draft-structured-review-draft-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-official-save-panel-draft-1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
