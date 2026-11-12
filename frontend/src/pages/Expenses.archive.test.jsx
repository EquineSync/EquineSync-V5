import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Expenses from "./Expenses";
import { useAuth } from "../context/AuthContext";
import { toast } from "sonner";
import { activeBarn, api } from "../lib/api";

// FF-36-R005 slice D, behind expense_corrections. Founder, 12 Nov 2026 (item 3f): "Explanation for removing an expense
// is optional, but it is recommended to support transparency principal".
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({}) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() }, activeBarn: { get: jest.fn() }, fmtDate: (value) => value || "" }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);

const record = { id: "e1", updated_at: "2026-11-10T09:00:00+00:00", data: { vendor: "Hay store", category: "feed", amount: 25, spent_at: "2026-10-01" } };
const listing = (extra = {}) => ({ data: { records: [record], expense_report: { status: "ready", groups: [], expense_rows: [] }, ...extra } });
const URL = "/feature-modules/expenses/records/e1";
const SEEN = { seen_updated_at: "2026-11-10T09:00:00+00:00" };   // the version the sheet showed (record.updated_at)

beforeEach(() => {
  jest.clearAllMocks(); activeBarn.get.mockReturnValue("barn-a");
  useAuth.mockReturnValue({ user: { id: "manager-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" } });
  api.get.mockResolvedValue(listing({ corrections_enabled: true }));
});

const renderPage = () => render(<MemoryRouter><Expenses /></MemoryRouter>);
const openSheet = async () => { fireEvent.click(await screen.findByTestId("expense-archive-e1")); return screen.findByTestId("expense-archive-sheet"); };
const archive = async () => { await act(async () => { fireEvent.click(screen.getByTestId("expense-archive-submit")); }); };
const deleteBody = () => api.delete.mock.calls[0][1].data;

test("with the switch off Archive stays one tap and sends no reason", async () => {
  api.get.mockResolvedValue(listing());
  api.delete.mockResolvedValue({ data: { ok: true } });
  renderPage();
  const button = await screen.findByTestId("expense-archive-e1");
  await act(async () => { fireEvent.click(button); });
  expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument();
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(api.delete.mock.calls[0][0]).toBe(URL);
  expect(deleteBody()).toBeUndefined();
  expect(toast.success).toHaveBeenCalledWith("Archived");
});

test("with the switch on Archive asks for a reason, says it is optional and recommended and why, and sends nothing yet", async () => {
  renderPage();
  await openSheet();
  expect(screen.getByText("Why are you archiving it? (optional)")).toBeInTheDocument();
  expect(screen.getByTestId("expense-archive-reason-hint").textContent)
    .toBe("Recommended: a reason keeps the barn's records transparent. It is kept with the expense. 0/500");
  expect(screen.getByTestId("expense-archive-subject").textContent).toBe("Hay store · feed · 2026-10-01");
  expect(screen.getByTestId("expense-archive-submit")).toBeEnabled();     // a reason is never required
  expect(api.delete).not.toHaveBeenCalled();
});

test("a reason given is sent trimmed with the archive", async () => {
  api.delete.mockResolvedValue({ data: { ok: true } });
  renderPage();
  await openSheet();
  fireEvent.change(screen.getByTestId("expense-archive-reason"), { target: { value: "  Entered twice  " } });
  await archive();
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(api.delete.mock.calls[0][0]).toBe(URL);
  expect(deleteBody()).toEqual({ ...SEEN, reason: "Entered twice" });
  expect(toast.success).toHaveBeenCalledWith("Archived");
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
  expect(api.get).toHaveBeenCalledTimes(2);
});

test.each(["", "   "])("with no reason (%p) the expense is archived, sending only the version it showed", async (typed) => {
  api.delete.mockResolvedValue({ data: { ok: true } });
  renderPage();
  await openSheet();
  fireEvent.change(screen.getByTestId("expense-archive-reason"), { target: { value: typed } });
  await archive();
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(deleteBody()).toEqual(SEEN);
  expect(toast.success).toHaveBeenCalledWith("Archived");
});

test("Cancel closes the sheet and archives nothing", async () => {
  renderPage();
  await openSheet();
  fireEvent.change(screen.getByTestId("expense-archive-reason"), { target: { value: "Entered twice" } });
  fireEvent.click(screen.getByTestId("expense-archive-cancel"));
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
  expect(api.delete).not.toHaveBeenCalled();
});

// The server's real refusals: the request model's 422 is a list naming the field; a reason the server can't keep is a
// coded 409; every other 409 (an older version, or a change landing during the save) means the expense changed.
const STALE = "This expense changed since you opened it. Reload and archive the current version.";
const NOT_KEPT = "A reason can't be kept with this expense right now, so it was not archived. Reload, then archive it again.";
test.each([
  ["a reason over the limit", { response: { status: 422, data: { detail: [{ type: "string_too_long", loc: ["body", "reason"], msg: "String should have at most 500 characters" }] } } },
    "Keep the reason to 500 characters.", false],
  ["another refused field", { response: { status: 422, data: { detail: [{ type: "string_too_long", loc: ["body", "seen_updated_at"], msg: "String should have at most 64 characters" }] } } },
    "The expense was not archived. Reload before trying again.", false],
  ["a version someone has since changed", { response: { status: 409, data: { detail: STALE } } }, STALE, true],
  ["a change landing during the save", { response: { status: 409, data: { detail: "The setup source changed while saving." } } }, STALE, true],
  ["a reason the server can't keep", { response: { status: 409, data: { detail: { code: "reason_not_kept", message: NOT_KEPT } } } }, NOT_KEPT, true],
  ["a 409 without words", { response: { status: 409, data: {} } }, STALE, true],
  ["no expense write", { response: { status: 403, data: { detail: "Permission denied" } } },
    "This expense can no longer be archived here. It may already be archived, or your access changed.", false],
  ["already archived", { response: { status: 404 } }, "This expense can no longer be archived here. It may already be archived, or your access changed.", false],
  ["a network error", { message: "Network Error" }, "The expense may not have been archived. Reload before trying again.", false],
])("a failed archive (%s) keeps the sheet and the typed reason and says what happened", async (_name, failure, words, reload) => {
  api.delete.mockRejectedValue(failure);
  renderPage();
  await openSheet();
  fireEvent.change(screen.getByTestId("expense-archive-reason"), { target: { value: "Entered twice" } });
  await archive();
  expect(screen.getByTestId("expense-archive-error").textContent).toBe(words + (reload ? "Reload" : ""));
  expect(Boolean(screen.queryByTestId("expense-archive-reload"))).toBe(reload);
  expect(screen.getByTestId("expense-archive-reason")).toHaveValue("Entered twice");
  expect(toast.success).not.toHaveBeenCalled();
});

test("Reload after a 409 closes the sheet, reloads the list and puts focus on Refresh", async () => {
  api.delete.mockRejectedValue({ response: { status: 409, data: { detail: STALE } } });
  renderPage();
  await openSheet();
  await archive();
  expect(api.get).toHaveBeenCalledTimes(1);
  await act(async () => { fireEvent.click(screen.getByTestId("expense-archive-reload")); });
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.delete).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.getByTestId("expenses-refresh")).toHaveFocus());
});

test("the reason field is named by its question alone and described by the recommendation, not the counter", async () => {
  renderPage();
  await openSheet();
  fireEvent.change(screen.getByTestId("expense-archive-reason"), { target: { value: "Entered twice" } });
  const field = screen.getByRole("textbox", { name: "Why are you archiving it? (optional)" });
  expect(field).toBe(screen.getByTestId("expense-archive-reason"));
  expect(field).toHaveAccessibleDescription("Recommended: a reason keeps the barn's records transparent. It is kept with the expense.");
});

test("a double submit sends one archive", async () => {
  let finish;
  api.delete.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  renderPage();
  await openSheet();
  const form = screen.getByTestId("expense-archive-submit").closest("form");
  await act(async () => { fireEvent.submit(form); fireEvent.submit(form); });
  expect(api.delete).toHaveBeenCalledTimes(1);
  await act(async () => finish({ data: { ok: true } }));
});

// A modal keeps keyboard focus inside while open and gives it back to the Archive control when it closes.
test("Tab and Shift+Tab stay inside the archive sheet", async () => {
  renderPage();
  await openSheet();
  const close = screen.getByTestId("expense-archive-close");
  const submit = screen.getByTestId("expense-archive-submit");
  await waitFor(() => expect(screen.getByTestId("expense-archive-reason")).toHaveFocus());
  submit.focus();
  fireEvent.keyDown(submit, { key: "Tab" });
  expect(close).toHaveFocus();
  fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
  expect(submit).toHaveFocus();
});

// fireEvent.click does not focus the button, as a mouse click in Safari does not: the sheet must be told its opener.
test("closing the sheet gives focus back to the Archive control that opened it", async () => {
  renderPage();
  const opener = await screen.findByTestId("expense-archive-e1");
  fireEvent.click(opener);
  await screen.findByTestId("expense-archive-sheet");
  fireEvent.click(screen.getByTestId("expense-archive-cancel"));
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
  await waitFor(() => expect(opener).toHaveFocus());
});

test("Escape closes the sheet and archives nothing", async () => {
  renderPage();
  await openSheet();
  fireEvent.keyDown(screen.getByTestId("expense-archive-reason"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
  expect(api.delete).not.toHaveBeenCalled();
});

test("after a successful archive the list reloads and focus goes to Refresh, not the top of the page", async () => {
  api.delete.mockResolvedValue({ data: { ok: true } });
  renderPage();
  const opener = await screen.findByTestId("expense-archive-e1");
  fireEvent.click(opener);
  await screen.findByTestId("expense-archive-sheet");
  let reloaded;   // the reload is still on the network, as it is in a browser, so the loader has replaced the row
  api.get.mockImplementationOnce(() => new Promise((resolve) => { reloaded = resolve; }));
  await archive();
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
  expect(screen.getByText("Loading expenses…")).toBeInTheDocument();
  expect(opener.isConnected).toBe(false);
  await waitFor(() => expect(screen.getByTestId("expenses-refresh")).toHaveFocus());
  await act(async () => reloaded(listing({ corrections_enabled: true })));
});

test("Escape while an archive is being sent keeps the sheet open", async () => {
  let finish;
  api.delete.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  renderPage();
  await openSheet();
  await act(async () => { fireEvent.click(screen.getByTestId("expense-archive-submit")); });
  fireEvent.keyDown(screen.getByTestId("expense-archive-sheet"), { key: "Escape" });   // the field is disabled while sending
  expect(screen.getByTestId("expense-archive-sheet")).toBeInTheDocument();
  expect(screen.getByTestId("expense-archive-submit")).toHaveTextContent("Archiving…");
  await act(async () => finish({ data: { ok: true } }));
  await waitFor(() => expect(screen.queryByTestId("expense-archive-sheet")).not.toBeInTheDocument());
});
