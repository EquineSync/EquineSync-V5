import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import AiAutomation from "./AiAutomation";
import { InputRecoveryProvider } from "../context/InputRecoveryContext";
import { api } from "../lib/api";

// Exercise the actual recovery hook and leave/pagehide registration. Only the
// encrypted storage boundary is replaced; this is not encryption/hosted proof.
const mockSessions = [];
const mockRetained = new Map();
let mockOpenOverride;
jest.mock("../lib/protectedDraftJournal", () => ({
  recoveryError: () => "Recovery unavailable",
  ProtectedDraftSession: class {
    constructor(options) {
      this.options = options;
      this.write = jest.fn(async value => {
        mockRetained.set(this.identity, JSON.parse(JSON.stringify(value)));
      });
      this.flush = jest.fn(async () => true);
      this.mirror = jest.fn();
      this.complete = jest.fn(async () => { this.completed = true; return true; });
      mockSessions.push(this);
    }
    async open(descriptor) {
      this.descriptor = descriptor;
      this.identity = `${descriptor.record_id}:${descriptor.source_version}`;
      const result = mockOpenOverride?.(descriptor) || (mockRetained.has(this.identity)
        ? { restored: true, value: mockRetained.get(this.identity) } : { restored: false });
      const resolved = await result;
      if (!this.locked) { this.key = {}; this.options.onState({ status: "ready" }); }
      return resolved;
    }
    async seal() { this.locked = true; this.key = null; return true; }
  },
}));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "cedar" }, fmtDate: x => x }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "cedar", role: "barn_manager" } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

const V1 = "a".repeat(64);
const V2 = "b".repeat(64);
const oldNote = "SYNTHETIC PRIVATE V1 — retain without approval";
const oldPrivate = {
  reviewNote: oldNote, candidateEdits: { 0: { storage_location: "Private V1 shelf" } },
  candidateDisposition: {}, pendingSave: null,
};
const stablePrivate = { reviewNote: "Separate stable private note", candidateEdits: {}, candidateDisposition: {}, pendingSave: null };
const source = (id, version = V1, quantity = 2) => ({
  id, source_type: "photo_inventory", output_version: version, status: "draft_ready", review_status: "pending_review",
  draft_only: true, review_required: true,
  draft_result: { draft_inventory_candidates: [{ item_name: `Synthetic ${id} feed`, quantity, unit: "bags", category: "feed", storage_location: "Shelf A" }] },
});
let jobs;
let history;
const historyRow = { draft_id: "private-v1", record_id: "versioned", source_version: V1, current_source_version: V2, historical: true, read_only: true, unconfirmed: true };
beforeEach(() => {
  jest.clearAllMocks(); mockSessions.length = 0; mockRetained.clear(); mockOpenOverride = null;
  mockRetained.set(`versioned:${V1}`, JSON.parse(JSON.stringify(oldPrivate)));
  mockRetained.set(`stable:${V1}`, JSON.parse(JSON.stringify(stablePrivate)));
  jobs = [source("versioned"), source("stable")]; history = [];
  api.get.mockImplementation(async url => {
    if (url === "/ai/draft-jobs?limit=25") return { data: { jobs } };
    if (url === "/ai/draft-jobs/usage-policy") return { data: {} };
    if (url === "/recovery-drafts") return { data: { drafts: history, has_more: false } };
    if (url === "/recovery-drafts/private-v1/ai-history") return { data: {
      ...historyRow, original_output_available: true, original_output: source("versioned"), private_input: oldPrivate,
    } };
    throw new Error(`Unexpected GET ${url}`);
  });
  api.post.mockResolvedValue({ data: {} });
});

const note = () => screen.getByTestId("ai-draft-review-note-versioned");
const currentSession = () => mockSessions.findLast(s => s.descriptor?.record_id === "versioned" && s.descriptor.source_version === V2);
function mount() { return render(<MemoryRouter><InputRecoveryProvider><AiAutomation /></InputRecoveryProvider></MemoryRouter>); }
async function refreshVersion() {
  jobs = [source("versioned", V2, 3), source("stable")]; history = [historyRow];
  await userEvent.click(screen.getByTestId("ai-draft-refresh"));
  await waitFor(() => expect(screen.getByTestId("ai-inventory-observation-versioned-0")).toHaveTextContent("Observed in photo (not total stock): 3 bags"));
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-versioned-0")).toHaveValue("");
  await waitFor(() => expect(currentSession()?.key).toBeTruthy());
}
async function initialRestore() {
  mount();
  await waitFor(() => expect(note()).toHaveValue(oldNote));
  expect(screen.getByTestId("ai-draft-inventory-edit-storage_location-versioned-0")).toHaveValue("Private V1 shelf");
}

test("refresh separates the current version from the historical private note and retains the other job", async () => {
  await initialRestore(); await refreshVersion();
  expect(note()).toHaveValue("");
  expect(screen.getByTestId("ai-draft-inventory-edit-storage_location-versioned-0")).toHaveValue("");
  expect(screen.getByTestId("ai-draft-review-note-stable")).toHaveValue(stablePrivate.reviewNote);
  const historical = screen.getByTestId("ai-history-private-v1");
  await userEvent.click(within(historical).getByRole("button", { name: "View historical unconfirmed draft" }));
  expect(await within(historical).findByText(oldNote)).toBeInTheDocument();
  expect(within(historical).getByText("Private V1 shelf")).toBeInTheDocument();
  expect(within(historical).queryByRole("textbox")).not.toBeInTheDocument();
  expect(mockRetained.get(`versioned:${V1}`)).toEqual(oldPrivate);
  expect(currentSession().write).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

test("editing and pagehide preserve only current-version input, without resaving the historical note", async () => {
  await initialRestore(); await refreshVersion();
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-quantity-versioned-0"), { target: { value: "4" } });
  await waitFor(() => expect(currentSession().write).toHaveBeenCalled());
  fireEvent(window, new Event("pagehide"));
  await waitFor(() => expect(currentSession().flush).toHaveBeenCalled());
  expect(mockRetained.get(`versioned:${V2}`)).toEqual({ reviewNote: "", candidateEdits: { 0: { quantity: "4" } }, candidateDisposition: {}, pendingSave: null });
  fireEvent.change(note(), { target: { value: "Reviewed only V2" } });
  await waitFor(() => expect(mockRetained.get(`versioned:${V2}`).reviewNote).toBe("Reviewed only V2"));
  expect(mockRetained.get(`versioned:${V1}`)).toEqual(oldPrivate);
  expect(api.post).not.toHaveBeenCalled();
});

test("explicit current review never submits the historical note", async () => {
  await initialRestore(); await refreshVersion();
  await userEvent.click(screen.getByTestId("ai-draft-reviewed-versioned"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/versioned/review", { action: "approved_no_save", note: null, expected_output_version: V2 });
  expect(mockRetained.get(`versioned:${V1}`)).toEqual(oldPrivate);
});

test("official confirmation uses only current-version values and preserves the historical copy", async () => {
  await initialRestore(); await refreshVersion();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-versioned"));
  const submit = screen.getByTestId("ai-draft-official-save-confirm-submit-versioned");
  expect(submit).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-checkbox-versioned"));
  await userEvent.click(submit);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/versioned/official-save", expect.objectContaining({
    expected_output_version: V2, reviewer_note: "Confirmed Inventory save from AI draft review.",
    items: [expect.objectContaining({ quantity: null, storage_location: null })],
  }));
  expect(mockRetained.get(`versioned:${V2}`).reviewNote).toBe("");
  expect(mockRetained.get(`versioned:${V1}`)).toEqual(oldPrivate);
});

test("an independently retained current-version note can restore without adopting the historical note", async () => {
  await initialRestore();
  mockRetained.set(`versioned:${V2}`, { ...stablePrivate, reviewNote: "My independently retained V2 note" });
  await refreshVersion();
  await waitFor(() => expect(note()).toHaveValue("My independently retained V2 note"));
  expect(mockRetained.get(`versioned:${V1}`)).toEqual(oldPrivate);
  expect(api.post).not.toHaveBeenCalled();
});

test("a delayed V1 restore cannot populate the current-version editor", async () => {
  let resolveOld;
  mockOpenOverride = descriptor => descriptor.record_id === "versioned" && descriptor.source_version === V1
    ? new Promise(resolve => { resolveOld = resolve; }) : null;
  mount(); await screen.findByTestId("ai-draft-review-note-versioned");
  await refreshVersion();
  await act(async () => resolveOld({ restored: true, value: oldPrivate }));
  expect(note()).toHaveValue("");
  expect(screen.getByTestId("ai-draft-inventory-edit-storage_location-versioned-0")).toHaveValue("");
  expect(currentSession().write).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a checked V1 confirmation disappears on refresh and V2 requires a fresh confirmation", async () => {
  await initialRestore();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-versioned"));
  await userEvent.click(screen.getByTestId("ai-draft-official-save-checkbox-versioned"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-submit-versioned")).toBeEnabled();
  await refreshVersion();
  expect(screen.queryByTestId("ai-draft-official-save-confirm-versioned")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-versioned"));
  expect(screen.getByTestId("ai-draft-official-save-confirm-submit-versioned")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a late V1 review acknowledgement cannot complete the current-version private recovery", async () => {
  await initialRestore();
  let resolveReview;
  api.post.mockReturnValueOnce(new Promise(resolve => { resolveReview = resolve; }));
  await userEvent.click(screen.getByTestId("ai-draft-reviewed-versioned"));
  mockRetained.set(`versioned:${V2}`, { ...stablePrivate, reviewNote: "Retained only for V2" });
  await refreshVersion();
  await waitFor(() => expect(note()).toHaveValue("Retained only for V2"));
  const v2Session = currentSession();
  await act(async () => resolveReview({ data: {} }));
  await waitFor(() => expect(note()).toHaveValue("Retained only for V2"));
  expect(v2Session.complete).not.toHaveBeenCalled();
  expect(mockRetained.get(`versioned:${V2}`).reviewNote).toBe("Retained only for V2");
  expect(api.post).toHaveBeenCalledTimes(1);
});
