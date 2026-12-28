// FF-43-R003 PR 2 (IDENTITY_FEATURES=legal_hold_screen): the legal hold screen, against what GET
// /admin/retention/legal-holds serves. With no `screen` in the answer (the switch off) nothing of it shows.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import AdminLegalHolds, { LegalHoldsEntry, STEP_UP, coversWords, placeBody } from "./AdminLegalHolds";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: (d) => `[${d}]` }));

const hold = (over = {}) => ({ id: "h-1", reference: "Notice 2026-12", reason: "Synthetic litigation hold",
  scope: { user_id: "u-1", barn_id: null, record_id: null, collection: null }, status: "active",
  placed_at: "2026-12-01T10:00:00Z", lifted_at: null, lift_note: null, ...over });
const serve = (holds, screenFlags) => api.get.mockResolvedValue({ data: { holds, ...(screenFlags ? { screen: screenFlags } : {}) } });
const SUPER = { can_place: true, can_lift: true };
const READER = { can_place: false, can_lift: false };
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => { jest.clearAllMocks(); });

test("with the switch off neither the entry nor the page shows anything", async () => {
  serve([hold()], null);
  const { container } = render(<MemoryRouter><LegalHoldsEntry /><AdminLegalHolds /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(container).toBeEmptyDOMElement();
});

test("the Reports entry counts the active holds and opens the screen", async () => {
  serve([hold(), hold({ id: "h-2" })], READER);
  render(<MemoryRouter><LegalHoldsEntry /></MemoryRouter>);
  expect(await screen.findByTestId("admin-legal-holds-entry")).toHaveTextContent(
    "Legal holdsRecords kept past their retention date because of a written legal notice. 2 active.");
  expect(screen.getByTestId("admin-legal-holds-open")).toHaveAttribute("href", "/admin/portal/legal-holds");
  expect(api.get).toHaveBeenCalledWith("/admin/retention/legal-holds", { params: { status: "active" } });
});

test("a reader sees each hold and what it covers, with no place or lift", async () => {
  serve([hold()], READER);
  render(<MemoryRouter><AdminLegalHolds /></MemoryRouter>);
  const row = await screen.findByTestId("admin-legal-hold-h-1");
  expect(row).toHaveTextContent("Notice 2026-12");
  expect(row).toHaveTextContent("Synthetic litigation hold");
  expect(row).toHaveTextContent("Covers the account u-1.");
  expect(row).toHaveTextContent("Placed [2026-12-01T10:00:00Z].");
  expect(screen.queryByTestId("admin-legal-hold-lift-h-1")).toBeNull();
  expect(screen.queryByTestId("admin-legal-hold-place")).toBeNull();
});

test("the filter reads the lifted holds, which say when and with what note", async () => {
  serve([hold()], READER);
  render(<MemoryRouter><AdminLegalHolds /></MemoryRouter>);
  await screen.findByTestId("admin-legal-hold-h-1");
  serve([hold({ status: "lifted", lifted_at: "2026-12-20T09:00:00Z", lift_note: "Matter closed" })], READER);
  fireEvent.click(screen.getByTestId("admin-legal-holds-filter-lifted"));
  await waitFor(() => expect(api.get).toHaveBeenLastCalledWith("/admin/retention/legal-holds", { params: { status: "lifted" } }));
  const row = await screen.findByText("Note: Matter closed");
  expect(row.closest("li")).toHaveTextContent("Lifted [2026-12-20T09:00:00Z].");
});

test("an empty list says so", async () => {
  serve([], READER);
  render(<MemoryRouter><AdminLegalHolds /></MemoryRouter>);
  expect(await screen.findByTestId("admin-legal-holds-empty")).toHaveTextContent("No active holds.");
});

test("a super admin places a hold on a record, with its collection", async () => {
  serve([], SUPER);
  api.post.mockResolvedValue({ data: hold() });
  render(<MemoryRouter><AdminLegalHolds /></MemoryRouter>);
  await screen.findByTestId("admin-legal-hold-place");
  const save = screen.getByTestId("admin-legal-hold-place-save");
  fill("Written notice reference", " Notice 2026-14 ");
  fill("Reason", " Synthetic reason ");
  fireEvent.change(screen.getByTestId("admin-legal-hold-covers"), { target: { value: "record_id" } });
  expect(save).toBeDisabled();   // no id yet
  fill("Record id", " r-9 ");
  fill("Collection (optional)", " invoices ");
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/retention/legal-holds", {
    reference: "Notice 2026-14", reason: "Synthetic reason", scope: { record_id: "r-9", collection: "invoices" } }));
  expect(toast.success).toHaveBeenCalledWith("Hold placed.");
});

test("a super admin lifts a hold with a note, and a step-up refusal keeps the form and says what to do", async () => {
  serve([hold()], SUPER);
  render(<MemoryRouter><AdminLegalHolds /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("admin-legal-hold-lift-h-1"));
  fill("Note (optional)", " Matter closed ");
  api.post.mockRejectedValueOnce({ response: { status: 403, headers: { "x-privileged-session": "step_up_required" } } });
  fireEvent.click(screen.getByTestId("admin-legal-hold-lift-save-h-1"));
  expect(await screen.findByTestId("admin-legal-hold-notice-h-1")).toHaveTextContent(STEP_UP);
  expect(screen.getByLabelText("Note (optional)")).toHaveValue(" Matter closed ");
  api.post.mockResolvedValueOnce({ data: hold({ status: "lifted" }) });
  fireEvent.click(screen.getByTestId("admin-legal-hold-lift-save-h-1"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/admin/retention/legal-holds/h-1/lift", { note: "Matter closed" }));
  expect(toast.success).toHaveBeenCalledWith("Hold lifted.");
});

test("what a hold covers, and the place body", () => {
  expect(coversWords({ barn_id: "b-1" })).toBe("Covers the barn b-1.");
  expect(coversWords({ record_id: "r-1" })).toBe("Covers the record r-1.");
  expect(coversWords({ user_id: "u-1", barn_id: "b-1" })).toBe("Covers the account u-1; the barn b-1.");
  expect(placeBody({ reference: "R1 ", reason: " why", covers: "barn_id", id: " b-2 ", collection: "x" }))
    .toEqual({ reference: "R1", reason: "why", scope: { barn_id: "b-2" } });
});
