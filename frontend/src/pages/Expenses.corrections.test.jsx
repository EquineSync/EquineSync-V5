import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Expenses from "./Expenses";
import { useAuth } from "../context/AuthContext";
import { toast } from "sonner";
import { activeBarn, api } from "../lib/api";
import { changedFields } from "../components/ExpenseCorrectionSheet";

// FF-36-R005 slice C: the Correct control on each expense row, behind expense_corrections.
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({}) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() }, activeBarn: { get: jest.fn() }, fmtDate: (value) => value || "" }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);

const SEEN = "2026-11-10T09:00:00.000001+00:00";
const record = (extra = {}) => ({ id: "e1", updated_at: SEEN, data: { vendor: "Hay store", category: "feed", amount: 25, spent_at: "2026-10-01", notes: "" }, ...extra });
const listing = (records, extra = {}) => ({ data: { records, expense_report: { status: "ready", groups: [], expense_rows: [] }, ...extra } });

const open = async () => { fireEvent.click(await screen.findByTestId("expense-correct-e1")); return screen.findByTestId("expense-correct-sheet"); };
const type = (key, value) => fireEvent.change(screen.getByTestId(`expense-correct-${key}`), { target: { value } });
const submit = () => screen.getByTestId("expense-correct-submit");

beforeEach(() => {
  jest.clearAllMocks(); activeBarn.get.mockReturnValue("barn-a");
  useAuth.mockReturnValue({ user: { id: "manager-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" } });
  api.get.mockResolvedValue(listing([record()], { corrections_enabled: true }));
});

const renderPage = () => render(<MemoryRouter><Expenses /></MemoryRouter>);

test("with the switch off an uncorrected expense offers no Correct control", async () => {
  api.get.mockResolvedValue(listing([record()]));
  renderPage();
  await screen.findByTestId("expense-row-e1");
  expect(screen.queryByTestId("expense-correct-e1")).not.toBeInTheDocument();
});

test.each([["review_status", "unreviewed"], ["original", {}], ["corrections", []]])("with the switch off an expense carrying %s keeps its Correct control", async (key, value) => {
  api.get.mockResolvedValue(listing([record({ [key]: value })]));
  renderPage();
  expect(await screen.findByTestId("expense-correct-e1")).toBeInTheDocument();
});

test("a correction sends only what changed, the reason and the version it was opened from", async () => {
  api.patch.mockResolvedValue({ data: {} });
  renderPage();
  await open();
  expect(screen.getByTestId("expense-correct-vendor")).toHaveValue("Hay store");
  expect(screen.getByTestId("expense-correct-amount")).toHaveValue("25");
  expect(submit()).toBeDisabled();
  type("amount", "30");
  expect(submit()).toBeDisabled();                       // no reason yet
  type("reason", "   ");
  expect(submit()).toBeDisabled();                       // a blank reason is no reason
  type("reason", "  Receipt says 30  ");
  expect(submit()).toBeEnabled();
  await act(async () => { fireEvent.click(submit()); });
  expect(api.patch).toHaveBeenCalledTimes(1);
  expect(api.patch.mock.calls[0][0]).toBe("/feature-modules/expenses/records/e1");
  expect(api.patch.mock.calls[0][1]).toEqual({ data: { amount: 30 }, reason: "Receipt says 30", seen_updated_at: SEEN });   // a number, as Add stores it
  expect(toast.success).toHaveBeenCalledWith("Correction saved");
  await waitFor(() => expect(screen.queryByTestId("expense-correct-sheet")).not.toBeInTheDocument());
  expect(api.get).toHaveBeenCalledTimes(2);              // the list reloads to show the correction and "Not reviewed yet"
});

test.each(["25", "25.00", " 25 "])("an amount typed as the stored number (%p) is no change", async (typed) => {
  renderPage();
  await open();
  type("amount", "30"); type("amount", typed); type("reason", "typo");
  expect(submit()).toBeDisabled();
});

test.each(["$30", "30,00", "abc"])("an amount that is not a complete number (%p) is not sent and the input stays", async (typed) => {
  renderPage();
  await open();
  type("amount", typed); type("reason", "typo");
  await act(async () => { fireEvent.click(submit()); });
  expect(api.patch).not.toHaveBeenCalled();
  expect(screen.getByTestId("expense-correct-error")).toHaveTextContent("Amount must be a complete number. Your input is retained.");
  expect(screen.getByTestId("expense-correct-amount")).toHaveValue(typed);
});

test("a cleared amount is sent as blank, for the server to refuse as required", async () => {
  api.patch.mockRejectedValue({ response: { status: 422, data: { detail: "Missing required field(s): amount" } } });
  renderPage();
  await open();
  type("amount", ""); type("reason", "typo");
  await act(async () => { fireEvent.click(submit()); });
  expect(api.patch.mock.calls[0][1].data).toEqual({ amount: "" });
  expect(screen.getByTestId("expense-correct-error")).toHaveTextContent("Missing required field(s): amount");
});

test("a reason over 500 characters cannot be saved", async () => {
  renderPage();
  await open();
  type("vendor", "Feed barn"); type("reason", "x".repeat(501));
  expect(submit()).toBeDisabled();
  type("reason", "x".repeat(500));
  expect(submit()).toBeEnabled();
});

test("a double tap sends one correction", async () => {
  let finish; api.patch.mockImplementation(() => new Promise((done) => { finish = done; }));
  renderPage();
  await open();
  type("amount", "30"); type("reason", "typo");
  fireEvent.click(submit()); fireEvent.click(submit());
  expect(api.patch).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: {} }); });
});

test("a second submit while the first is in flight sends nothing, even with the button bypassed", async () => {
  let finish; api.patch.mockImplementation(() => new Promise((done) => { finish = done; }));
  renderPage();
  await open();
  type("amount", "30"); type("reason", "typo");
  const form = submit().closest("form");
  fireEvent.submit(form); fireEvent.submit(form);       // Enter in a field submits the form without the button
  expect(api.patch).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: {} }); });
});

test("a stale version says so, keeps the typed correction and offers a reload", async () => {
  api.patch.mockRejectedValue({ response: { status: 409, data: { detail: "changed" } } });
  renderPage();
  await open();
  type("amount", "30"); type("reason", "typo");
  await act(async () => { fireEvent.click(submit()); });
  expect(screen.getByTestId("expense-correct-error")).toHaveTextContent("This expense changed since you opened it. Reload and correct the current version.");
  expect(screen.getByTestId("expense-correct-amount")).toHaveValue("30");
  expect(screen.getByTestId("expense-correct-reason")).toHaveValue("typo");
  expect(toast.success).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("expense-correct-reload"));
  await waitFor(() => expect(screen.queryByTestId("expense-correct-sheet")).not.toBeInTheDocument());
  expect(api.get).toHaveBeenCalledTimes(2);
});

test.each([
  [{ response: { status: 422, data: { detail: "Missing required field(s): vendor" } } }, "Missing required field(s): vendor"],
  [{ response: { status: 422, data: { detail: [{ msg: "x" }] } } }, "This correction was not accepted. Check the fields and the reason."],
  [{ response: { status: 404, data: { detail: "Current record not found" } } }, "You can no longer correct this expense. It may have been archived, or your access changed."],
  [{ response: { status: 403, data: {} } }, "You can no longer correct this expense. It may have been archived, or your access changed."],
  [new Error("Network Error"), "The correction may not have been saved. Reload the expenses before trying again."],
  [{ response: { status: 500, data: {} } }, "The correction may not have been saved. Reload the expenses before trying again."],
])("a refused or unknown save says what happened (%#)", async (failure, words) => {
  api.patch.mockRejectedValue(failure);
  renderPage();
  await open();
  type("amount", "30"); type("reason", "typo");
  await act(async () => { fireEvent.click(submit()); });
  expect(screen.getByTestId("expense-correct-error")).toHaveTextContent(words);
  expect(screen.queryByTestId("expense-correct-reload")).not.toBeInTheDocument();
  expect(screen.getByTestId("expense-correct-sheet")).toBeInTheDocument();
});

test("cancel closes the sheet and sends nothing", async () => {
  renderPage();
  await open();
  type("amount", "30"); type("reason", "typo");
  fireEvent.click(screen.getByTestId("expense-correct-cancel"));
  expect(screen.queryByTestId("expense-correct-sheet")).not.toBeInTheDocument();
  expect(api.patch).not.toHaveBeenCalled();
});

test("changedFields compares numbers as numbers and other fields as text", () => {
  const amount = { key: "amount", type: "number" }; const notes = { key: "notes" }; const vendor = { key: "vendor" };
  expect(changedFields({ amount: 25, notes: null }, { amount: "25", notes: "" }, [amount, notes])).toEqual({});
  expect(changedFields({ amount: "25" }, { amount: "25.0" }, [amount])).toEqual({});
  expect(changedFields({ amount: 25 }, { amount: "25.5" }, [amount])).toEqual({ amount: 25.5 });
  expect(changedFields({ amount: "abc" }, { amount: "30" }, [amount])).toEqual({ amount: 30 });   // a stored unreadable amount can be fixed
  expect(changedFields({ notes: "late" }, { notes: "" }, [notes])).toEqual({ notes: "" });
  expect(changedFields({ vendor: "25" }, { vendor: "25.0" }, [vendor])).toEqual({ vendor: "25.0" });
});

// The lead (15 Nov 2026): the stale-review refusal goes in the small server PR's checks. The server's refusal is tested
// (test_expense_corrections.py, test_a_review_of_an_older_version_is_refused_and_writes_nothing); the page's side was not.
test("a review names the version on screen, and a refused one says the expense may have changed", async () => {
  const review = () => screen.findByTestId("expense-review-e1");
  api.get.mockResolvedValue(listing([record({ review_status: "unreviewed" })], { corrections_enabled: true }));
  api.post.mockResolvedValueOnce({ data: {} });
  renderPage();
  fireEvent.click(await review());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0, 2)).toEqual(["/feature-modules/expenses/records/e1/review", { seen_updated_at: SEEN }]);
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Marked reviewed"));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "changed" } } });
  fireEvent.click(await review());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not mark this expense reviewed. It may have changed: refresh and review the current version."));
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(await review()).toBeInTheDocument();
});
