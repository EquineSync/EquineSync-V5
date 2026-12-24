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

// FF-05-R006: one room photo, many objects. A candidate that is really two
// items is split; two that are one item are merged. Neither guesses a count.
const names = () => api.post.mock.calls[0][1].items.map((item) => item.name);

test("a candidate split into two saves as two items, each with an unknown count", async () => {
  await open();
  fireEvent.click(screen.getByTestId("ai-draft-inventory-split-observed-0"));
  expect(screen.getByTestId("ai-draft-inventory-candidate-observed-3")).toBeInTheDocument();
  expect(screen.getByTestId("ai-draft-inventory-unsplit-observed-0")).toBeInTheDocument();
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-item_name-observed-1"), { target: { value: "Second saddle" } });
  expect(screen.getByTestId("ai-draft-inventory-edit-quantity-observed-0")).toHaveValue("");
  await submit();
  const items = api.post.mock.calls[0][1].items;
  expect(items).toHaveLength(4);
  expect(items[1].name).toBe("Second saddle");
  expect(items.slice(0, 2).every((item) => item.quantity === null)).toBe(true);
  expect(items[0].notes.join(" ")).toMatch(/Part 1 of 2 split in review/);
});

test("a candidate merged into another is saved once, with the merge noted", async () => {
  await open();
  const before = screen.getAllByTestId(/^ai-draft-inventory-candidate-observed-\d$/).length;
  const target = screen.getByTestId("ai-draft-inventory-candidate-name-observed-1").textContent;
  fireEvent.change(screen.getByTestId("ai-draft-inventory-merge-observed-2"), { target: { value: "1" } });
  expect(screen.getByTestId("ai-draft-inventory-merged-observed-2")).toHaveTextContent(`merged into ${target}`);
  await submit();
  const items = api.post.mock.calls[0][1].items;
  expect(items).toHaveLength(before - 1);
  expect(items[1].notes.join(" ")).toMatch(/Merged in review with/);
});

test("undoing a merge or a split restores the original candidates", async () => {
  await open();
  fireEvent.change(screen.getByTestId("ai-draft-inventory-merge-observed-2"), { target: { value: "1" } });
  fireEvent.click(screen.getByTestId("ai-draft-inventory-unmerge-observed-2"));
  expect(screen.queryByTestId("ai-draft-inventory-merged-observed-2")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("ai-draft-inventory-split-observed-0"));
  fireEvent.click(screen.getByTestId("ai-draft-inventory-unsplit-observed-0"));
  expect(screen.queryByTestId("ai-draft-inventory-candidate-observed-3")).not.toBeInTheDocument();
  await submit();
  expect(api.post.mock.calls[0][1].items).toHaveLength(3);
});

test("a split kept in private recovery comes back after a reload", async () => {
  await open();
  act(() => mockReview.onRestore({ candidateEdits: { "0.2": { item_name: "Restored part" } },
    candidateDisposition: { 0: "split_into:2" }, pendingSave: null }));
  expect(screen.getByTestId("ai-draft-inventory-edit-item_name-observed-1")).toHaveValue("Restored part");
  await submit();
  expect(names()).toHaveLength(4);
});

// #1704: an undone split came back after a reload. The page tells the kept copy what an empty review is, so the copy
// follows the review back to how it opened, and a copy restored over the page replaces what the page held.
test("an undone split leaves a review copy with nothing to bring back", async () => {
  await open();
  expect(mockReview.isEmptyCopy(mockReview.value)).toBe(true);
  fireEvent.click(screen.getByTestId("ai-draft-inventory-split-observed-0"));
  expect(mockReview.isEmptyCopy(mockReview.value)).toBe(false);
  fireEvent.click(screen.getByTestId("ai-draft-inventory-unsplit-observed-0"));
  expect(mockReview.value).toEqual({ reviewNote: "", candidateEdits: {}, candidateDisposition: {}, pendingSave: null });
  expect(mockReview.isEmptyCopy(mockReview.value)).toBe(true);
  expect(mockReview.isEmptyCopy({ ...mockReview.value, reviewNote: "Checked the shelf" })).toBe(false);
});

test("a kept copy without the split replaces the split on screen instead of joining it", async () => {
  await open();
  fireEvent.click(screen.getByTestId("ai-draft-inventory-split-observed-0"));
  expect(screen.getByTestId("ai-draft-inventory-candidate-observed-3")).toBeInTheDocument();
  act(() => mockReview.onRestore({ reviewNote: "", candidateEdits: {}, candidateDisposition: {}, pendingSave: null }));
  expect(screen.queryByTestId("ai-draft-inventory-candidate-observed-3")).not.toBeInTheDocument();
  expect(screen.queryByTestId("ai-draft-inventory-unsplit-observed-0")).not.toBeInTheDocument();
  await submit();
  expect(names()).toHaveLength(3);
});

test("split parts carry earlier edits under their own names, and two parts with one name are not saved", async () => {
  await open();
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-category-observed-0"), { target: { value: "tack" } });
  fireEvent.click(screen.getByTestId("ai-draft-inventory-split-observed-0"));
  expect(screen.getByTestId("ai-draft-inventory-edit-item_name-observed-0")).toHaveValue("English saddle (part 1)");
  expect(screen.getByTestId("ai-draft-inventory-edit-category-observed-1")).toHaveValue("tack");
  fireEvent.change(screen.getByTestId("ai-draft-inventory-edit-item_name-observed-1"), { target: { value: "English saddle (part 1)" } });
  fireEvent.click(screen.getByTestId("ai-draft-official-save-open-inventory-observed"));
  expect(toast.error).toHaveBeenCalledWith("Give each split part its own name before saving, or they will be saved as one item.");
  expect(screen.queryByTestId("ai-draft-official-save-confirm-observed")).not.toBeInTheDocument();
});

test("a candidate merged into one that is then rejected comes back to be saved", async () => {
  await open();
  fireEvent.change(screen.getByTestId("ai-draft-inventory-merge-observed-2"), { target: { value: "1" } });
  fireEvent.click(screen.getByTestId("ai-draft-inventory-mark-rejected-observed-1"));
  expect(screen.queryByTestId("ai-draft-inventory-merged-observed-2")).not.toBeInTheDocument();
  await submit();
  expect(names()).toEqual(expect.arrayContaining(["green container"]));
  expect(api.post.mock.calls[0][1].items).toHaveLength(2);
});
