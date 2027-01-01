// The daily check's way out of a held command (#1700, the lead's word 7883259487), on #1888's held-save exit.
// The drawer's draft holds a command the device's queue already sent or dismissed (its tab closed before the draft was
// completed): Record Check can't send it again and the draft can't be deleted. The drawer says so, asks the server
// what is known of it (POST /recovery-drafts/held-save), and clears it: the form then opens empty.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "staff", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), subscribe: () => () => {}, retired: jest.fn(),
  SUBMISSION_RETIRED: "submission_retired" }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), message: jest.fn() } }));
import { api } from "../lib/api";
import { enqueue, retired } from "../lib/writeQueue";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { toast } from "sonner";
import { DailyCheckDrawer } from "./CareLedgerTab";

const COMMAND = { id: "command-one", kind: "daily_check", path: "/horse-ledger/horse/daily-checks",
  body: { status: "ok", client_write_id: "command-one", check_type: "general", checked_at: "2026-12-20T07:00:00Z",
    notes: "Hay net checked" } };
const HELD = { check_type: "general", status: "ok", notes: "Hay net checked", submission_id: "command-one",
  submission: COMMAND };
const CONTEXT = { adapter: "care_daily_check", subject_id: "horse", record_id: null,
  source_version: "check_type:general" };
const sentAlready = (button = "Record Check") => "This check was already sent or dismissed on this device, so "
  + `${button} can't send it again. Check whether it is on the ledger.`;
const SENT_ALREADY = sentAlready();
const USE_THE_EXIT = "Use Check Recorded Check to see whether this check is on the ledger.";
const ANSWERS = {
  saved: "Saved: this check is on the ledger. Clearing the held check keeps it.",
  not_saved: "Not saved: this check is not on the ledger. Clearing the held check discards it; you can record it "
    + "again.",
  not_confirmed: "Not confirmed: this check went to staff review as a possible duplicate, or its outcome isn't "
    + "known. Check the ledger before recording it again. Clearing the held check leaves the ledger as it is.",
};
const CLEARED = {
  saved: "Held check cleared. The check stays on the ledger.",
  not_saved: "Held check cleared. That check was not recorded; you can record it again.",
  not_confirmed: "Held check cleared. Check the ledger before you record it again.",
};

let recovery;
beforeEach(() => {
  recovery = { status: "account", ready: true, update: jest.fn().mockResolvedValue(true),
    preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: jest.fn() };
  useProtectedDraft.mockReset(); useProtectedDraft.mockReturnValue(recovery);
  enqueue.mockReset(); retired.mockReset(); retired.mockReturnValue(false); api.post.mockReset();
  toast.success.mockReset(); toast.message.mockReset(); toast.error.mockReset();
});
const lastOptions = () => useProtectedDraft.mock.calls[useProtectedDraft.mock.calls.length - 1][0];
const drawer = async (props = {}) => {
  const view = render(<DailyCheckDrawer horseId="horse" mode="new" initialType="general" onClose={jest.fn()}
    onSaved={jest.fn()} {...props} />);
  await act(async () => { lastOptions().onRestore(HELD); });
  return view;
};

test("a restored check the queue already sent or dismissed says so and offers to check it", async () => {
  retired.mockReturnValue(true);
  await drawer();
  expect(retired).toHaveBeenCalledWith("command-one");
  expect(screen.getByText(SENT_ALREADY)).toBeInTheDocument();
  expect(screen.queryByText(/awaiting a durable queue handoff/)).toBeNull();
  expect(screen.getByRole("button", { name: "Check Recorded Check" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Clear Held Check" })).toBeNull();
  expect(lastOptions().canSubmit).toBe(false);   // the leave dialog's Submit Changes can't send it again either
});

test("a restored check still in the queue keeps the handoff notice, and no exit", async () => {
  await drawer();
  expect(screen.getByText(/awaiting a durable queue handoff/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Check Recorded Check" })).toBeNull();
  expect(lastOptions().canSubmit).not.toBe(false);   // Retry, and Submit Changes, still send it
});

test("Record Check refused by the queue as already sent or dismissed offers the exit", async () => {
  enqueue.mockImplementation(() => { throw Object.assign(new Error("This submission was already completed or "
    + "dismissed. Review its recorded outcome before making a new command."), { code: "submission_retired" }); });
  await drawer();
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  expect(await screen.findByText(SENT_ALREADY)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Check Recorded Check" })).toBeInTheDocument();
  expect(recovery.complete).not.toHaveBeenCalled();
});

test.each(Object.keys(ANSWERS))("Check recorded check answers %s and leaves the held check as it is",
  async (change) => {
  retired.mockReturnValue(true);
  api.post.mockResolvedValue({ data: { change, cleared: false } });
  const onSaved = jest.fn();
  await drawer({ onSaved });
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  expect(await screen.findByText(ANSWERS[change])).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/recovery-drafts/held-save", { ...CONTEXT, clear: false });
  expect(screen.getByRole("button", { name: "Clear Held Check" })).toBeInTheDocument();
  expect(onSaved).not.toHaveBeenCalled();
  expect(screen.getByTestId("daily-check-drawer-notes")).toHaveValue("Hay net checked");
});

test.each(Object.keys(ANSWERS))("Clear held check, answered %s, clears it and reopens the form", async (change) => {
  retired.mockReturnValue(true);
  api.post.mockResolvedValueOnce({ data: { change, cleared: false } })
    .mockResolvedValueOnce({ data: { change, cleared: true } });
  const onSaved = jest.fn();
  await drawer({ onSaved });
  const reset = lastOptions().resetToken;
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  await userEvent.click(await screen.findByRole("button", { name: "Clear Held Check" }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(CLEARED[change]));
  expect(api.post).toHaveBeenLastCalledWith("/recovery-drafts/held-save", { ...CONTEXT, clear: true });
  expect(lastOptions().resetToken).not.toBe(reset);   // the draft reopens: empty, as the server cleared it
  expect(lastOptions().value.submission).toBeNull();
  if (change === "saved") {
    expect(onSaved).toHaveBeenCalledTimes(1);   // the check is on the ledger: the drawer closes and the ledger reloads
  } else {
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.getByTestId("daily-check-drawer-notes")).toHaveValue("");
    expect(screen.queryByText(SENT_ALREADY)).toBeNull();
  }
});

test("an answer that is not one of the three is not trusted, and nothing is cleared", async () => {
  retired.mockReturnValue(true);
  api.post.mockResolvedValue({ data: { change: "maybe", cleared: true } });
  const onSaved = jest.fn();
  await drawer({ onSaved });
  const reset = lastOptions().resetToken;
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  expect(await screen.findByText("The held check could not be checked. Try again.")).toBeInTheDocument();
  expect(lastOptions().resetToken).toBe(reset);
  expect(lastOptions().value.submission).toEqual(COMMAND);
  expect(onSaved).not.toHaveBeenCalled(); expect(toast.success).not.toHaveBeenCalled();
});

test("a refused check keeps the held check and says to try again", async () => {
  retired.mockReturnValue(true);
  api.post.mockRejectedValue(Object.assign(new Error("Request failed with status code 503"),
    { response: { status: 503 } }));
  await drawer();
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  expect(await screen.findByText("The held check could not be checked. Try again.")).toBeInTheDocument();
  expect(lastOptions().value.submission).toEqual(COMMAND);
});

const AMEND_CHECK = { id: "check", check_type: "water", status: "needs_attention", amended_at: "2026-12-19T10:00:00Z",
  notes: "Trough low", payload: { water: { level: "low" } } };
const AMEND_HELD = { ...HELD, check_type: "water", submission: { ...COMMAND, kind: "daily_check_amend",
  path: "/horse-ledger/horse/daily-checks/check" } };
test("an amendment's exit asks by the amendment's own context", async () => {
  retired.mockReturnValue(true);
  api.post.mockResolvedValue({ data: { change: "not_saved", cleared: false } });
  render(<DailyCheckDrawer horseId="horse" mode="amend" check={AMEND_CHECK} onClose={jest.fn()} onSaved={jest.fn()} />);
  await act(async () => { lastOptions().onRestore(AMEND_HELD); });
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  await screen.findByText(ANSWERS.not_saved);
  expect(api.post).toHaveBeenCalledWith("/recovery-drafts/held-save", { adapter: "care_daily_check",
    subject_id: "horse", record_id: "check", source_version: "2026-12-19T10:00:00Z", clear: false });
});

// FF-39-R006 D5: an amendment is held for review when it arrived after a newer edit to the check, not as a duplicate.
test("an amendment held for review says it arrived after a newer edit", async () => {
  retired.mockReturnValue(true);
  api.post.mockResolvedValue({ data: { change: "not_confirmed", cleared: false } });
  render(<DailyCheckDrawer horseId="horse" mode="amend" check={AMEND_CHECK} onClose={jest.fn()} onSaved={jest.fn()} />);
  await act(async () => { lastOptions().onRestore(AMEND_HELD); });
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  expect(await screen.findByText("Not confirmed: this change went to staff review because the check was edited after "
    + "you made it. Check the ledger before you amend it again. Clearing the held check leaves the ledger as it is."))
    .toBeInTheDocument();
  expect(screen.queryByText(ANSWERS.not_confirmed)).toBeNull();
});

// The review of b3144825: what the drawer says and does around the exit.
test("an amendment's held check names its own button, Save Amendment", async () => {
  retired.mockReturnValue(true);
  render(<DailyCheckDrawer horseId="horse" mode="amend" check={AMEND_CHECK} onClose={jest.fn()} onSaved={jest.fn()} />);
  await act(async () => { lastOptions().onRestore(AMEND_HELD); });
  expect(screen.getByText(sentAlready("Save Amendment"))).toBeInTheDocument();
});

test("Record Check while the check is held sends nothing again and points to the exit", async () => {
  retired.mockReturnValue(true);
  await drawer();
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  expect(await screen.findByText(USE_THE_EXIT)).toBeInTheDocument();
  expect(recovery.preserve).not.toHaveBeenCalled();
  expect(enqueue).not.toHaveBeenCalled();
});

test("after a clear, Record Check's earlier refusal is no longer shown", async () => {
  enqueue.mockImplementation(() => { throw Object.assign(new Error("This submission was already completed or "
    + "dismissed. Review its recorded outcome before making a new command."), { code: "submission_retired" }); });
  api.post.mockResolvedValueOnce({ data: { change: "not_saved", cleared: false } })
    .mockResolvedValueOnce({ data: { change: "not_saved", cleared: true } });
  await drawer();
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  expect(await screen.findByText(/already completed or dismissed/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  await userEvent.click(await screen.findByRole("button", { name: "Clear Held Check" }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(CLEARED.not_saved));
  expect(screen.queryByText(/already completed or dismissed/)).toBeNull();
});

test("after a clear, an amendment's form opens again from the check as it is", async () => {
  retired.mockReturnValue(true);
  api.post.mockResolvedValueOnce({ data: { change: "not_saved", cleared: false } })
    .mockResolvedValueOnce({ data: { change: "not_saved", cleared: true } });
  render(<DailyCheckDrawer horseId="horse" mode="amend" check={AMEND_CHECK} onClose={jest.fn()} onSaved={jest.fn()} />);
  await act(async () => { lastOptions().onRestore({ ...AMEND_HELD, notes: "Typed then", payload: {
    water: { level: "full" } } }); });
  await userEvent.click(screen.getByRole("button", { name: "Check Recorded Check" }));
  await userEvent.click(await screen.findByRole("button", { name: "Clear Held Check" }));
  await waitFor(() => expect(lastOptions().value.submission).toBeNull());
  expect(lastOptions().value.notes).toBe("Trough low");
  expect(lastOptions().value.payload.water).toEqual({ level: "low" });
});
