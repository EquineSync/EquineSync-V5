// G1 WS-D5: the shared import panel shows the API's row review, blocks the
// commit on errors, and sends the reviewed rows back with reviewed: true.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn" } }) }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "account", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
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

beforeEach(() => { api.post.mockReset(); toast.error.mockReset(); });

test("preview lists every row with its status and the held row's reason", async () => {
  api.post.mockResolvedValueOnce({ data: previewResponse() });
  render(<CsvImportPanel kind="riders" label="riders" />);
  await pasteAndPreview();
  expect(api.post).toHaveBeenCalledWith("/onboarding/csv-preview", expect.objectContaining({ kind: "riders" }), { _expectedUser: "manager", _expectedBarn: "barn" });
  expect(await screen.findByTestId("riders-csv-row-1")).toHaveAttribute("data-status", "ready");
  expect(screen.getByTestId("riders-csv-row-2")).toHaveAttribute("data-status", "hold");
  expect(screen.getByTestId("riders-csv-row-2")).toHaveTextContent(/Guardian review required/);
  expect(screen.getByTestId("riders-csv-summary")).toHaveTextContent("1 ready · 1 held");
  expect(screen.getByTestId("riders-csv-commit")).toBeEnabled();
  expect(screen.getByTestId("riders-csv-commit")).toHaveTextContent("Import 1 riders");
});

test("commit sends the previewed rows with the review marker and reports holds", async () => {
  const onImported = jest.fn();
  api.post
    .mockResolvedValueOnce({ data: previewResponse() })
    .mockResolvedValueOnce({ data: { state: "completed", result: { created: 1, skipped: 0, held: 1, errors: 0, kind: "riders" } } });
  render(<CsvImportPanel kind="riders" label="riders" onImported={onImported} />);
  await pasteAndPreview();
  await userEvent.click(await screen.findByTestId("riders-csv-commit"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/onboarding/commands/csv-riders", { request_id: expect.any(String), base_version: "fresh-preview", data: { kind: "riders", rows, reviewed: true } }, { _expectedUser: "manager", _expectedBarn: "barn" }));
  await waitFor(() => expect(onImported).toHaveBeenCalledWith(expect.objectContaining({ created: 1, held: 1 })));
});

test("an error row disables the commit and says why", async () => {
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
  expect(screen.getByTestId("riders-csv-blocked")).toHaveTextContent(/Fix the error rows/);
  await userEvent.click(screen.getByTestId("riders-csv-commit"));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("previewing with nothing pasted never calls the API", async () => {
  render(<CsvImportPanel kind="riders" label="riders" />);
  await userEvent.click(screen.getByTestId("riders-csv-toggle"));
  await userEvent.click(screen.getByTestId("riders-csv-preview"));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Paste or upload a CSV first");
});
