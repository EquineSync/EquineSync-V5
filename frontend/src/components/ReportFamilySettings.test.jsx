import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ReportFamilyDownloads from "./ReportFamilyDownloads";
import { emptyChoice, settingsBody } from "./ReportFamilySettings";
import { api } from "../lib/api";

// FF-37-R002 / R014: the report-settings controls, shown only when GET /reports/families carries `settings`
// (COMMS_FEATURES=report_settings). Synthetic catalogue and rows only.
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => null } }));

const SOURCES = [
  { key: "invoices", label: "Invoices", readable: true, permitted_columns: ["id", "status", "total"], date_fields: ["issue_date"] },
  { key: "payments", label: "Payments", readable: true, permitted_columns: ["id", "amount"], date_fields: ["processed_at"] },
];
const SETTINGS = { views: ["detail", "summary"], periods: ["all", "this_month", "last_30_days", "custom"],
  preview_rows: 20, default_group_by: "status" };
const catalogue = (settings = SETTINGS) => ({ items: [{ key: "finance", label: "Finance", readable: true, sources: SOURCES }],
  ...(settings ? { settings } : {}) });
const SAVED = { items: [{ id: "rset_1", name: "Paid this month", readable: true, definition: {
  family: "finance", view: "summary", period: { kind: "this_month" }, columns: {}, group_by: "status", filters: { status: "paid" } } }] };
let click;

function mockGets({ settings = SETTINGS, saved = { items: [] } } = {}) {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/reports/families" ? catalogue(settings) : saved }));
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "manager", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
  mockGets();
  api.post.mockResolvedValue({ data: new Blob(["SYNTHETIC"]), headers: { "content-type": "application/pdf" } });
  URL.createObjectURL = jest.fn(() => "blob:synthetic"); URL.revokeObjectURL = jest.fn();
  click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});
afterEach(() => click.mockRestore());

const openSettings = async () => {
  await userEvent.click(await screen.findByText("Report settings"));
};

test("switch off: no settings controls, no saved-settings read, and downloads send what they always did", async () => {
  mockGets({ settings: null });
  render(<ReportFamilyDownloads />);
  await userEvent.click(await screen.findByRole("button", { name: "Download Finance PDF" }));
  expect(screen.queryByText("Report settings")).toBeNull();
  expect(screen.queryByText("Saved report settings")).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/reports/families"]);
  expect(api.post.mock.calls[0][1]).toEqual({ format: "pdf" });
});

test("switch on with nothing chosen: the download request is unchanged", async () => {
  render(<ReportFamilyDownloads />);
  await screen.findByText("Report settings");
  await userEvent.click(screen.getByRole("button", { name: "Download Finance Excel" }));
  expect(api.post.mock.calls[0][1]).toEqual({ format: "xlsx" });
});

test("summary, group by, a preset period and unticked columns go with the download", async () => {
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.click(screen.getByRole("radio", { name: "Summary" }));
  await userEvent.selectOptions(screen.getByRole("combobox", { name: /Group by/ }), "total");
  await userEvent.selectOptions(screen.getByRole("combobox", { name: /Period/ }), "this_month");
  await userEvent.click(within(screen.getByRole("group", { name: "Payments columns" })).getByRole("checkbox", { name: "amount" }));
  await userEvent.click(screen.getByRole("button", { name: "Download Finance PDF" }));
  expect(api.post.mock.calls[0][1]).toEqual({ format: "pdf", view: "summary", group_by: "total",
    period: { kind: "this_month" }, columns: { payments: ["id"] } });
});

test("a custom period needs both dates before preview or save", async () => {
  api.post.mockResolvedValue({ data: { row_count: 0, sections: [], context: {} } });
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.selectOptions(screen.getByRole("combobox", { name: /Period/ }), "custom");
  expect(screen.getByRole("button", { name: "Preview Finance report" })).toBeDisabled();
  await userEvent.type(screen.getByLabelText("From"), "2026-10-01");
  await userEvent.type(screen.getByLabelText("To"), "2026-10-31");
  await userEvent.click(screen.getByRole("button", { name: "Preview Finance report" }));
  expect(api.post.mock.calls[0][0]).toBe("/reports/families/finance/preview");
  expect(api.post.mock.calls[0][1]).toEqual({ format: "xlsx", period: { kind: "custom", start: "2026-10-01", end: "2026-10-31" } });
});

test("the preview shows the period, time zone, as-of and the first rows, as the server sent them", async () => {
  api.post.mockResolvedValue({ data: { row_count: 3, skipped_sources: [], context: {
    as_of: "2026-11-15T12:00:00+00:00", coverage_state: "complete",
    period: { kind: "this_month", label: "This month", timezone: "America/Denver", start_local: "2026-11-01", end_local: "2026-11-30" },
    view: { view: "summary", group_by: "status" } },
    sections: [{ title: "Invoices", source_key: "invoices", columns: ["status", "count"], row_count: 3,
      rows: [{ status: "paid", count: 2 }, { status: "open", count: 1 }] }] } });
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.click(screen.getByRole("button", { name: "Preview Finance report" }));
  const preview = await screen.findByLabelText("Report preview");
  expect(within(preview).getByText("Period: This month (2026-11-01 to 2026-11-30); time zone America/Denver")).toBeInTheDocument();
  expect(within(preview).getByText("As of 2026-11-15T12:00:00+00:00")).toBeInTheDocument();
  expect(within(preview).getByText("View: Summary, grouped by status")).toBeInTheDocument();
  expect(within(preview).getByText("Preview: 3 summary rows")).toBeInTheDocument(); // rows, never "records"
  expect(within(preview).getByText("Invoices: 3 rows, first 2 shown")).toBeInTheDocument();
  expect(within(preview).getByRole("cell", { name: "paid" })).toBeInTheDocument();
  expect(click).not.toHaveBeenCalled(); // a preview downloads nothing
});

test("saving keeps the choices and filters under a name, then lists it", async () => {
  api.post.mockResolvedValue({ data: { id: "rset_9", name: "Open invoices", readable: true,
    definition: { family: "finance", view: "detail", period: { kind: "last_30_days" }, columns: {}, group_by: null, filters: { status: "open" } } } });
  render(<ReportFamilyDownloads />);
  await userEvent.type(await screen.findByLabelText("Status"), "open");
  await openSettings();
  await userEvent.selectOptions(screen.getByRole("combobox", { name: /Period/ }), "last_30_days");
  await userEvent.type(screen.getByLabelText(/Setting name/), "Open invoices");
  await userEvent.click(screen.getByRole("button", { name: "Save Finance report setting" }));
  expect(api.post.mock.calls[0]).toEqual(["/reports/settings", { name: "Open invoices", family: "finance",
    filters: { status: "open" }, period: { kind: "last_30_days" } }, expect.anything()]);
  expect(await screen.findByText('Saved "Open invoices" to your report settings.')).toBeInTheDocument();
  expect(within(screen.getByLabelText("Saved report settings")).getByText("Open invoices")).toBeInTheDocument();
});

test("using a saved setting loads its choices and filters; deleting asks once more", async () => {
  mockGets({ saved: SAVED });
  api.delete.mockResolvedValue({ data: { ok: true, id: "rset_1" } });
  render(<ReportFamilyDownloads />);
  await userEvent.click(await screen.findByRole("button", { name: "Use report setting Paid this month" }));
  expect(screen.getByLabelText("Status")).toHaveValue("paid");
  await userEvent.click(screen.getByRole("button", { name: "Download Finance PDF" }));
  expect(api.post.mock.calls[0][1]).toEqual({ format: "pdf", filters: { status: "paid" }, view: "summary",
    group_by: "status", period: { kind: "this_month" } });
  await userEvent.click(screen.getByRole("button", { name: "Delete report setting Paid this month" }));
  expect(api.delete).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Confirm delete Paid this month" }));
  expect(api.delete.mock.calls[0][0]).toBe("/reports/settings/rset_1");
  expect(await screen.findByText('Deleted "Paid this month".')).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Use report setting Paid this month" })).toBeNull();
});

test("switched off after the page loaded: each control answers as its route does", async () => {
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "Not found" } } });
  api.delete.mockRejectedValue({ response: { status: 404, data: { detail: "Not found" } } });
  mockGets({ saved: SAVED });
  render(<ReportFamilyDownloads />);
  await openSettings();
  const off = "Report settings are not available right now. Refresh report downloads.";
  await userEvent.click(screen.getByRole("button", { name: "Preview Finance report" }));
  expect(await screen.findByText(off)).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText(/Setting name/), "Anything");
  await userEvent.click(screen.getByRole("button", { name: "Save Finance report setting" }));
  expect(await screen.findByText(off)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Delete report setting Paid this month" }));
  await userEvent.click(screen.getByRole("button", { name: "Confirm delete Paid this month" }));
  expect(await screen.findByText(off)).toBeInTheDocument();
  expect(click).not.toHaveBeenCalled();
});

test("a refused choice shows the server's own reason", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You already have a report setting with that name." } } });
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.type(screen.getByLabelText(/Setting name/), "Duplicate");
  await userEvent.click(screen.getByRole("button", { name: "Save Finance report setting" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("You already have a report setting with that name.");
});

test("a family this account cannot read has no settings controls", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/reports/families"
    ? { items: [{ key: "finance", label: "Finance", readable: false, sources: SOURCES }], settings: SETTINGS } : { items: [] } }));
  render(<ReportFamilyDownloads />);
  expect(await screen.findByText("No sources available to this account.")).toBeInTheDocument();
  expect(screen.queryByText("Report settings")).toBeNull();
});

test("an incomplete choice holds every download, not only preview and save", async () => {
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.selectOptions(screen.getByRole("combobox", { name: /Period/ }), "custom");
  await userEvent.type(screen.getByLabelText("From"), "2026-10-01");
  expect(screen.getByRole("button", { name: "Download Finance PDF" })).toBeDisabled();
  await userEvent.type(screen.getByLabelText("To"), "2026-10-31");
  expect(screen.getByRole("button", { name: "Download Finance PDF" })).toBeEnabled();
  const payments = within(screen.getByRole("group", { name: "Payments columns" }));
  await userEvent.click(payments.getByRole("checkbox", { name: "id" }));
  await userEvent.click(payments.getByRole("checkbox", { name: "amount" }));
  expect(screen.getByText("Keep at least one Payments column.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Download Finance Excel" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Preview Finance report" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused file download shows the server's reason from inside the Blob", async () => {
  api.post.mockRejectedValue({ response: { status: 422, data: new Blob([JSON.stringify({ detail: "Choose a view: detail or summary." })]) } });
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.click(screen.getByRole("radio", { name: "Summary" }));
  await userEvent.click(screen.getByRole("button", { name: "Download Finance PDF" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Choose a view: detail or summary.");
  expect(click).not.toHaveBeenCalled();
});

test("changing the filters clears a preview that no longer describes the download", async () => {
  api.post.mockResolvedValue({ data: { row_count: 1, sections: [], context: { as_of: "2026-11-15T12:00:00+00:00" } } });
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.click(screen.getByRole("button", { name: "Preview Finance report" }));
  expect(await screen.findByLabelText("Report preview")).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Status"), "p");
  expect(screen.queryByLabelText("Report preview")).toBeNull();
});

test("a saved setting this page cannot apply in full is never run wider", async () => {
  mockGets({ saved: { items: [{ id: "rset_2", name: "Typed", readable: true, definition: { family: "finance",
    view: "detail", period: { kind: "all" }, columns: {}, group_by: null, filters: { type: "hay" } } },
  { id: "rset_3", name: "Two statuses", readable: true, definition: { family: "finance", view: "detail",
    period: { kind: "all" }, columns: {}, group_by: null, filters: { status: ["paid", "open"] } } }] } });
  render(<ReportFamilyDownloads />);
  expect(await screen.findByRole("button", { name: "Use report setting Typed" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Use report setting Two statuses" })).toBeDisabled();
  expect(screen.getAllByText("(has filters this page cannot apply)")).toHaveLength(2);
});

test("a failed settings list says so and never claims there are none", async () => {
  api.get.mockImplementation((url) => (url === "/reports/families" ? Promise.resolve({ data: catalogue() })
    : Promise.reject(new Error("offline"))));
  render(<ReportFamilyDownloads />);
  expect(await screen.findByText("Saved report settings could not be loaded. Refresh report downloads.")).toBeInTheDocument();
  expect(screen.queryByText("No saved settings yet.")).toBeNull();
});

test("deleting a setting already deleted elsewhere says so; Keep cancels a delete", async () => {
  mockGets({ saved: SAVED });
  api.delete.mockRejectedValue({ response: { status: 404, data: { detail: "Report setting not found." } } });
  render(<ReportFamilyDownloads />);
  await userEvent.click(await screen.findByRole("button", { name: "Delete report setting Paid this month" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep report setting Paid this month" }));
  expect(api.delete).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Delete report setting Paid this month" }));
  await userEvent.click(screen.getByRole("button", { name: "Confirm delete Paid this month" }));
  expect(await screen.findByText('"Paid this month" was already deleted.')).toBeInTheDocument();
  expect(screen.queryByText("Report settings are not available right now. Refresh report downloads.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Use report setting Paid this month" })).toBeNull();
});

test("the period note names a source a period does not narrow, and a saved group-by stays visible", async () => {
  const sources = [...SOURCES, { key: "notes", label: "Notes", readable: true, permitted_columns: ["id", "kind"], date_fields: [] }];
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/reports/families"
    ? { items: [{ key: "finance", label: "Finance", readable: true, sources }], settings: SETTINGS }
    : { items: [{ id: "rset_4", name: "By gone column", readable: true, definition: { family: "finance", view: "summary",
      period: { kind: "all" }, columns: {}, group_by: "retired_column", filters: {} } }] } }));
  render(<ReportFamilyDownloads />);
  await userEvent.click(await screen.findByRole("button", { name: "Use report setting By gone column" }));
  await openSettings();
  expect(screen.getByText(/A period does not narrow Notes: it has no event date\./)).toBeInTheDocument();
  expect(screen.getByText(/A record with no date is left out when a period is chosen\./)).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: /Group by/ })).toHaveDisplayValue("retired_column (saved)");
});

test("save waits for the saved-settings list, so a late list cannot replace a new setting", async () => {
  let release;
  api.get.mockImplementation((url) => (url === "/reports/families" ? Promise.resolve({ data: catalogue() })
    : new Promise((resolve) => { release = () => resolve({ data: { items: [] } }); })));
  api.post.mockResolvedValue({ data: { id: "rset_new", name: "Fresh", readable: true,
    definition: { family: "finance", view: "detail", period: { kind: "all" }, columns: {}, group_by: null, filters: {} } } });
  render(<ReportFamilyDownloads />);
  await openSettings();
  await userEvent.type(screen.getByLabelText(/Setting name/), "Fresh");
  expect(screen.getByRole("button", { name: "Save Finance report setting" })).toBeDisabled();
  await act(async () => { release(); });
  await userEvent.click(screen.getByRole("button", { name: "Save Finance report setting" }));
  expect(await screen.findByText('Saved "Fresh" to your report settings.')).toBeInTheDocument();
  expect(within(screen.getByLabelText("Saved report settings")).getByText("Fresh")).toBeInTheDocument();
});

test("a column selection is sent unless it is exactly the permitted set, member for member", () => {
  const family = { sources: [{ key: "invoices", permitted_columns: ["id", "status"] }] };
  const choice = { ...emptyChoice(), columns: { invoices: ["id", "total"] } }; // made before the catalogue changed
  expect(settingsBody(choice, family)).toEqual({ columns: { invoices: ["id", "total"] } });
  expect(settingsBody({ ...emptyChoice(), columns: { invoices: ["status", "id"] } }, family)).toEqual({});
});
