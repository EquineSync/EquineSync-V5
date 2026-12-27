jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, preserve: jest.fn().mockResolvedValue(true), restore: jest.fn(), error: "", busy: false }) }));
// The shared panel preserves all reviewed rows and confirms only selected ready rows.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn" } }) }));
let mockRecoveryOptions;
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => {mockRecoveryOptions=options;return { status: "account", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };} }));
jest.mock("../../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() }, track: jest.fn() }));

import { toast } from "sonner";
import { api } from "../../lib/api";
import { CsvImportPanel } from "./RecordsStep";

const rows = [
  { full_name: "Grown Rider", age: "34" },
  { full_name: "Teen Rider", age: "15" },
];

function previewResponse(overrides = {}) {
  return {
    rows, count: 2, kind: "riders", source_version: "fresh-preview", import_kind_status: "active", review_required: true,
    row_reviews: [
      { row: 1, status: "ready", messages: [], display: "Grown Rider" },
      { row: 2, status: "hold", messages: ["Guardian review required (classified minor_13_to_17)."], display: "Teen Rider" },
    ],
    review_summary: { ready: 1, warnings: 0, holds: 1, errors: 0 },
    duplicates: [], commit_allowed: true, ...overrides,
  };
}

async function pasteAndPreview(text = "full_name,age\nGrown Rider,34\nTeen Rider,15\n") {
  await userEvent.click(screen.getByTestId("riders-csv-toggle"));
  await userEvent.type(screen.getByTestId("riders-csv-text"), text);
  await userEvent.click(screen.getByTestId("riders-csv-preview"));
}

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); toast.error.mockReset(); });

test("preview lists every row with its status and the held row's reason", async () => {
  api.post.mockResolvedValueOnce({ data: previewResponse() });
  render(<CsvImportPanel kind="riders" label="riders" />);
  await pasteAndPreview();
  expect(api.post).toHaveBeenCalledWith("/onboarding/csv-preview", expect.objectContaining({ kind: "riders" }), { _expectedUser: "manager", _expectedBarn: "barn" });
  expect(await screen.findByTestId("riders-csv-row-1")).toHaveAttribute("data-status", "ready");
  expect(screen.getByTestId("riders-csv-row-2")).toHaveAttribute("data-status", "hold");
  expect(screen.getByTestId("riders-csv-row-2")).toHaveTextContent(/Guardian review required/);
  expect(screen.getByTestId("riders-csv-summary")).toHaveTextContent("1 ready · 1 held");
  expect(screen.getByTestId("riders-csv-commit")).toBeDisabled();
  expect(screen.getByTestId("riders-csv-select-1")).not.toBeChecked();
  expect(screen.getByTestId("riders-csv-select-2")).toBeDisabled();
  await userEvent.click(screen.getByTestId("riders-csv-select-1"));
  expect(screen.getByTestId("riders-csv-commit")).toBeEnabled();
  expect(screen.getByTestId("riders-csv-commit")).toHaveTextContent("Import 1 Selected Riders");
});

test.each([
  ["owners and clients", "Owners and Clients"],
  [undefined, "Feed Templates"],
  ["terms of service for the barn's owners", "Terms of Service for the Barn's Owners"],
  ["on-site check-in times", "On-Site Check-In Times"],
])("the panel's heading gives the record type %s the menus' capitals", (label, inHeading) => {
  render(<CsvImportPanel kind="feed_templates" label={label} defaultOpen />);
  expect(screen.getByTestId("feed_templates-csv-panel")).toHaveTextContent(`Bulk Import ${inHeading} via CSV`);
});

test("commit sends the previewed rows with the review marker and reports holds", async () => {
  const onImported = jest.fn();
  api.post
    .mockResolvedValueOnce({ data: previewResponse() })
    .mockResolvedValueOnce({ data: { state: "completed", result: { created: 1, skipped: 0, held: 1, errors: 0, kind: "riders" } } });
  render(<CsvImportPanel kind="riders" label="riders" onImported={onImported} />);
  await pasteAndPreview();
  await userEvent.click(screen.getByTestId("riders-csv-select-1"));
  await userEvent.click(await screen.findByTestId("riders-csv-commit"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/onboarding/commands/csv-riders", { request_id: expect.any(String), base_version: "fresh-preview", data: { kind: "riders", rows, reviewed: true, selected_indexes: [0] } }, { _expectedUser: "manager", _expectedBarn: "barn" }));
  await waitFor(() => expect(onImported).toHaveBeenCalledWith(expect.objectContaining({ created: 1, held: 1 })));
});

test("an error row cannot be selected, but does not block an explicitly selected ready row", async () => {
  api.post.mockResolvedValueOnce({ data: previewResponse({
    row_reviews: [
      { row: 1, status: "ready", messages: [], display: "Grown Rider" },
      { row: 2, status: "error", messages: ["Missing required identity field."], display: null },
    ],
    review_summary: { ready: 1, warnings: 0, holds: 0, errors: 1 },
    commit_allowed: false,
  }) });
  render(<CsvImportPanel kind="riders" label="riders" />);
  await pasteAndPreview();
  expect(await screen.findByTestId("riders-csv-commit")).toBeDisabled();
  expect(screen.getByTestId("riders-csv-blocked")).toHaveTextContent(/Only ready rows can be selected/);
  await userEvent.click(screen.getByTestId("riders-csv-commit"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("riders-csv-select-2")).toBeDisabled();
  await userEvent.click(screen.getByTestId("riders-csv-select-1"));
  expect(screen.getByTestId("riders-csv-commit")).toBeEnabled();
});

test("all three mixed rows retain provenance while only the new horse is selected", async () => {
  const horseRows = [{ name: "New horse" }, { name: "Existing horse" }, { name: "" }];
  api.post.mockResolvedValueOnce({ data: {
    rows: horseRows, count: 3, source_version: "three-row-version", commit_allowed: false,
    row_reviews: [{ status: "ready", display: "New horse" }, { status: "warning", display: "Existing horse" }, { status: "error" }],
    review_summary: { ready: 1, warnings: 1, errors: 1, holds: 0 },
  } }).mockResolvedValueOnce({ data: { state: "completed", result: { kind: "horses", batch_id: "selected-batch", created: 1, skipped: 1, errors: 1, held: 0 } } });
  api.get.mockResolvedValue({ data: { created: 1, skipped: 1, errors: 1, rows: [
    { index: 0, state: "created", selected: true, record_id: "saved" },
    { index: 1, state: "skipped", selected: false }, { index: 2, state: "error", selected: false },
  ], source_indexes: [0, 1, 2] } });
  render(<CsvImportPanel kind="horses" defaultOpen />);
  await userEvent.type(screen.getByTestId("horses-csv-text"), "name\nNew horse\nExisting horse\n");
  await userEvent.click(screen.getByTestId("horses-csv-preview"));
  expect(await screen.findByTestId("horses-csv-select-2")).toBeDisabled();
  expect(screen.getByTestId("horses-csv-select-3")).toBeDisabled();
  await userEvent.click(screen.getByTestId("horses-csv-select-1"));
  await userEvent.click(screen.getByTestId("horses-csv-commit"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/onboarding/commands/csv-horses", expect.objectContaining({ base_version: "three-row-version", data: { kind: "horses", rows: horseRows, reviewed: true, selected_indexes: [0] } }), expect.any(Object)));
  await screen.findByText("Row 2: skipped · not selected");
  expect(screen.getByText("Row 3: error · not selected")).toBeInTheDocument();
  expect(screen.getByTestId("horses-csv-text")).toHaveValue("name\nNew horse\nExisting horse\n");
});

test("restored input and edits require fresh preview and new explicit selection", async () => {
  api.post.mockResolvedValue({ data: previewResponse() });
  render(<CsvImportPanel kind="riders" label="riders" />);
  await pasteAndPreview();
  await userEvent.click(screen.getByTestId("riders-csv-select-1"));
  await act(async () => mockRecoveryOptions.onRestore({ csvText: "full_name,age\nGrown Rider,34" }));
  expect(screen.queryByTestId("riders-csv-select-1")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByTestId("riders-csv-preview"));
  expect(await screen.findByTestId("riders-csv-select-1")).not.toBeChecked();
  await userEvent.click(screen.getByTestId("riders-csv-select-1"));
  await userEvent.type(screen.getByTestId("riders-csv-text"), "\nChanged,22");
  expect(screen.queryByTestId("riders-csv-commit")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("uncertain selected import restores its original request and checks only its receipt", async () => {
  api.post.mockResolvedValueOnce({ data: previewResponse() }).mockRejectedValueOnce(new Error("Connection interrupted"));
  api.get.mockImplementation(path => Promise.resolve({ data: path.startsWith("/onboarding/receipts/")
    ? { state: "completed", result: { created: 1, skipped: 0, held: 1, errors: 0, kind: "riders", batch_id: "known-batch" } }
    : { created: 1, held: 1, rows: [], source_indexes: [0, 1] } }));
  render(<CsvImportPanel kind="riders" label="riders" />);
  await pasteAndPreview();
  await userEvent.click(screen.getByTestId("riders-csv-select-1"));
  await userEvent.click(screen.getByTestId("riders-csv-commit"));
  await screen.findByText("Connection interrupted");
  const request = api.post.mock.calls.find(call => call[0] === "/onboarding/commands/csv-riders")[1];
  const retained = mockRecoveryOptions.value;
  expect(retained.pendingCreate.request_id).toBe(request.request_id);
  expect(retained).not.toHaveProperty("selectedIndexes");
  await act(async () => mockRecoveryOptions.onRestore(retained));
  expect(screen.queryByTestId("riders-csv-select-1")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Check Action Receipt" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`/onboarding/receipts/csv-riders/${request.request_id}`, expect.any(Object)));
  expect(api.post.mock.calls.filter(call => call[0].startsWith("/onboarding/commands/"))).toHaveLength(1);
  expect(screen.getByTestId("riders-csv-text")).toHaveValue(retained.csvText);
});

test("previewing with nothing pasted never calls the API", async () => {
  render(<CsvImportPanel kind="riders" label="riders" />);
  await userEvent.click(screen.getByTestId("riders-csv-toggle"));
  await userEvent.click(screen.getByTestId("riders-csv-preview"));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Paste or upload a CSV first");
});

test("late results from an older import cannot replace current counts or original row numbers",async()=>{
  let finishOld;
  api.get.mockImplementation(url=>url.includes('/old-batch')?new Promise(resolve=>{finishOld=resolve;}):Promise.resolve({data:{created:1,rows:[{index:0,state:'created'}],source_indexes:[7]}}));
  render(<CsvImportPanel kind="riders" label="riders"/>);
  await act(async()=>mockRecoveryOptions.onRestore({csvText:'old',lastResult:{batch_id:'old-batch',created:2,skipped:0,held:0,errors:0},pendingCreate:null}));
  await waitFor(()=>expect(finishOld).toBeDefined());
  await act(async()=>mockRecoveryOptions.onRestore({csvText:'current',lastResult:{batch_id:'new-batch',created:1,skipped:0,held:0,errors:0},pendingCreate:null}));
  await screen.findByText('Row 8: created');
  await act(async()=>finishOld({data:{created:99,rows:[{index:0,state:'created'}]}}));
  expect(screen.getByTestId('riders-csv-results')).toHaveTextContent('1 created');
  expect(screen.getByTestId('riders-csv-results')).not.toHaveTextContent('99 created');
  expect(screen.getByTestId('riders-csv-text')).toHaveValue('current');
});

test("FF-05-R003: the preview states where the rows go, the column mapping, who may import and that there is no bulk undo", async () => {
  api.post.mockResolvedValueOnce({ data: previewResponse({ dry_run: {
    destination: { barn_id: "barn", barn_name: "Willow Barn", kind: "riders", record_type: "Riders" },
    mapping: [{ column: "full_name", field: "full_name" }, { column: "dob", field: "birthdate" }, { column: "shoe_size", field: null }],
    ignored_columns: ["shoe_size"], absent_fields: ["skill_level"],
    permission: { who_may_commit: "Staff who manage rider records.", actor_may_commit: true },
    side_effects: ["A rider whose birthdate or age is missing or under 18 is held for guardian review, not created."],
    constraints: { undo: false, reconciliation: "receipt", statement: "There is no bulk undo: created records stay." },
  } }) });
  render(<CsvImportPanel kind="riders" label="riders" />);
  await pasteAndPreview();
  expect(await screen.findByTestId("riders-csv-destination")).toHaveTextContent("Riders in Willow Barn");
  expect(screen.getByTestId("riders-csv-mapping")).toHaveTextContent("full_name, dob → birthdate");
  expect(screen.getByTestId("riders-csv-mapping")).toHaveTextContent("ignored: shoe_size");
  expect(screen.getByTestId("riders-csv-mapping")).toHaveTextContent("not in file: skill_level");
  expect(screen.getByTestId("riders-csv-permission")).toHaveTextContent("Staff who manage rider records.");
  expect(screen.getByTestId("riders-csv-effects")).toHaveTextContent(/held for guardian review/);
  expect(screen.getByTestId("riders-csv-constraints")).toHaveTextContent("no bulk undo");
});

test("FF-05-R012: the rest of an import can be cancelled; saved rows keep their results", async () => {
  const horseRows = [{ name: "Aster" }, { name: "Birch" }];
  api.post.mockResolvedValueOnce({ data: {
    rows: horseRows, count: 2, source_version: "cancel-version", commit_allowed: true,
    row_reviews: [{ status: "ready", display: "Aster" }, { status: "ready", display: "Birch" }],
    review_summary: { ready: 2, warnings: 0, errors: 0, holds: 0 },
  } }).mockResolvedValueOnce({ data: { state: "completed", result: { kind: "horses", batch_id: "cancel-batch", created: 1, not_started: 1, skipped: 0, errors: 0, held: 0 } } })
    .mockResolvedValueOnce({ data: { kind: "horses", batch_id: "cancel-batch", created: 1, not_started: 0, cancelled: 1, skipped: 0, errors: 0, held: 0, pending: 0,
                                     cancelled_at: "2026-11-03T12:00:00+00:00", rows: [{ index: 0, state: "created", record_id: "saved" }, { index: 1, state: "cancelled" }], source_indexes: [0, 1] } });
  api.get.mockResolvedValue({ data: { created: 1, not_started: 1, skipped: 0, errors: 0, held: 0, pending: 0, rows: [
    { index: 0, state: "created", selected: true, record_id: "saved" }, { index: 1, state: "not_started", selected: false },
  ], source_indexes: [0, 1] } });
  render(<CsvImportPanel kind="horses" defaultOpen />);
  await userEvent.type(screen.getByTestId("horses-csv-text"), "name\nAster\nBirch\n");
  await userEvent.click(screen.getByTestId("horses-csv-preview"));
  await userEvent.click(await screen.findByTestId("horses-csv-select-1"));
  await userEvent.click(screen.getByTestId("horses-csv-commit"));
  await userEvent.click(await screen.findByTestId("horses-csv-cancel"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/onboarding/csv-results/horses/cancel-batch/cancel", {}, expect.any(Object)));
  expect(await screen.findByTestId("horses-csv-cancelled")).toHaveTextContent("never started");
  expect(screen.getByTestId("horses-csv-results")).toHaveTextContent("1 cancelled");
  expect(screen.queryByTestId("horses-csv-cancel")).not.toBeInTheDocument();
  // Starting another import closes the cancelled one, although its acknowledgement still counted untouched rows.
  await userEvent.click(screen.getByTestId("horses-csv-start-another"));
  await waitFor(() => expect(screen.queryByTestId("horses-csv-results")).not.toBeInTheDocument());
  expect(screen.getByTestId("horses-csv-text")).toHaveValue("");
});

test("FF-05-R012: committing a file whose import was cancelled says so instead of reporting an import", async () => {
  const horseRows = [{ name: "Aster" }, { name: "Birch" }];
  api.post.mockResolvedValueOnce({ data: {
    rows: horseRows, count: 2, source_version: "again-version", commit_allowed: true,
    row_reviews: [{ status: "ready", display: "Aster" }, { status: "ready", display: "Birch" }],
    review_summary: { ready: 2, warnings: 0, errors: 0, holds: 0 },
  } }).mockResolvedValueOnce({ data: { state: "completed", result: { kind: "horses", batch_id: "cancel-batch", created: 1, not_started: 0, cancelled: 1, skipped: 0, errors: 0, held: 0, pending: 0, cancelled_at: "2026-11-03T12:00:00+00:00" } } });
  api.get.mockResolvedValue({ data: { created: 1, cancelled: 1, cancelled_at: "2026-11-03T12:00:00+00:00", rows: [], source_indexes: [0, 1] } });
  render(<CsvImportPanel kind="horses" defaultOpen />);
  await userEvent.type(screen.getByTestId("horses-csv-text"), "name\nAster\nBirch\n");
  await userEvent.click(screen.getByTestId("horses-csv-preview"));
  await userEvent.click(await screen.findByTestId("horses-csv-select-1"));
  await userEvent.click(screen.getByTestId("horses-csv-commit"));
  expect(await screen.findByText(/the rest was cancelled/)).toBeInTheDocument();
  expect(toast.success).not.toHaveBeenCalled();
});
