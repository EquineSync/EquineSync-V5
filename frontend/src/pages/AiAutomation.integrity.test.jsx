import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (x) => x }));
const mockRecoveryPreserve = jest.fn(async () => true);
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true, preserve: mockRecoveryPreserve, update: async () => true, complete: async () => true, guardLeave: (action) => action() }) }));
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
