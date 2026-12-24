// An administrator's free periods (slice 1's routes, routes/admin_billing_actions.py), driven through the billing
// page: the list and its filter, one free period's record and history, and the three writes, with what is said when an
// answer is not plain. The routes take no idempotency key: a request sent again is matched by what it says, so a write
// whose answer was lost is sent again unchanged.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), put: jest.fn(), post: jest.fn() }, parseDate: (v) => new Date(v),
}));
let mockUser = { id: "admin-1", platform_role: "super_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";

const LIST = "/admin/billing/free-periods";
const NOTE = "Not covered by the payment gate: nothing changes when this free period ends.";
const barnPeriod = {
  id: "comp_barn_1", barn_id: "barn_1", owner_user_id: "user_1", plan_tier_code: "starter_barn", status: "active",
  ends_at: "2027-03-01T17:00:00.000000+00:00", state: "in_force", comped_by: "admin_1",
  comped_at: "2026-12-14T12:00:00.000000+00:00", comp_reason: "Pilot facility, free through the spring",
  canceled_at: null, comp_ended_by: null, comp_end_reason: null, payment_gate_covers: false, payment_gate_note: NOTE,
};
const trainerPeriod = {
  ...barnPeriod, id: "comp_user_2", barn_id: "user_2", owner_user_id: "user_2", plan_tier_code: "trainer_lesson_15",
  status: "canceled", state: "ended", ends_at: "2027-01-10T09:30:00.000000+00:00",
  canceled_at: "2026-12-20T10:00:00.000000+00:00", comp_ended_by: "admin_2", comp_end_reason: "The pilot finished early",
  payment_gate_covers: true, payment_gate_note: null,
};
const history = [
  { id: "ba_1", action: "free_period.grant", previous_ends_at: null, ends_at: barnPeriod.ends_at,
    reason: "Pilot facility, free through the spring", performed_by: "admin_1", created_at: barnPeriod.comped_at },
  { id: "ba_2", action: "free_period.extend", previous_ends_at: "2027-02-01T17:00:00.000000+00:00",
    ends_at: barnPeriod.ends_at, reason: "Second phase of the pilot", performed_by: "admin_1",
    created_at: "2026-12-16T12:00:00.000000+00:00" },
];
const detailUrl = (id) => `${LIST}/${id}`;
let records;
let listAnswer;

const off = { response: { status: 404, headers: {}, data: { detail: "Not found" } } };
const coded = (status, code) => ({ response: { status, headers: {}, data: { detail: { code, message: `server words for ${code}` } } } });
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Privileged session refused." } } };
const unconfirmed = coded(503, "comp_write_unconfirmed");
const lost = new Error("Network Error");
const listReads = () => api.get.mock.calls.filter(([url]) => url.startsWith(`${LIST}?`));
const sent = (n) => { const [url, body] = api.post.mock.calls[n]; return { url, body }; };
const tid = (name) => `admin-billing-free-periods-${name}`;

beforeEach(() => {
  mockUser = { id: "admin-1", platform_role: "super_admin" };
  api.get.mockReset();
  api.post.mockReset();
  records = {
    [detailUrl(barnPeriod.id)]: { free_period: barnPeriod, history, history_complete: true },
    [detailUrl(trainerPeriod.id)]: { free_period: trainerPeriod, history: [], history_complete: false },
  };
  listAnswer = () => ({ items: [barnPeriod, trainerPeriod], next_cursor: null });
  api.get.mockImplementation((url) => {
    if (url.startsWith(`${LIST}?`)) {
      const answer = listAnswer(url);
      return answer instanceof Error || answer?.response ? Promise.reject(answer) : Promise.resolve({ data: answer });
    }
    if (records[url]) return Promise.resolve({ data: records[url] });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
});

async function openTab() {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-free-periods"));
}
async function openRecord(period = barnPeriod) {
  await openTab();
  await userEvent.click(await screen.findByRole("button", { name: new RegExp(period.barn_id) }));
  return screen.findByTestId(tid("detail"));
}
async function fillGrant({ plan = "starter_barn", to = "barn", id = "barn_9", ends = "2027-05-01T08:15", reason = "Pilot facility for the spring" } = {}) {
  const form = await screen.findByTestId(tid("grant"));
  await userEvent.selectOptions(within(form).getByLabelText("Plan"), plan);
  if (to === "owner") await userEvent.click(within(form).getByLabelText(/A barn owner with no barn yet/));
  await userEvent.type(within(form).getByLabelText(/^(Barn id|User id)$/), id);
  await userEvent.type(within(form).getByLabelText("Ends (UTC)"), ends);
  await userEvent.type(within(form).getByLabelText("Reason"), reason);
  return form;
}
async function press(form, name) {
  await userEvent.click(within(form).getByRole("button", { name }));
}
const noticeOf = (form) => within(form).getByRole("status");

test("with the switch off the tab says so and offers nothing to write", async () => {
  listAnswer = () => off;
  await openTab();
  expect(await screen.findByTestId(tid("off"))).toHaveTextContent("Free periods are switched off on this server");
  expect(screen.queryByTestId(tid("grant"))).toBeNull();
});

test("a list read that fails says so and can be tried again", async () => {
  let fail = true;
  listAnswer = () => (fail ? coded(500, "boom") : { items: [barnPeriod], next_cursor: null });
  await openTab();
  expect(await screen.findByRole("alert")).toHaveTextContent("server words for boom");
  fail = false;
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("button", { name: /barn_1/ })).toBeInTheDocument();
});

test("the list shows each free period as the server orders it, and filters by state", async () => {
  await openTab();
  const table = await screen.findByRole("region", { name: "Free periods table" });
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Starter Barn");
  expect(rows[0]).toHaveTextContent("Mar 1, 2027, 5:00 PM UTC");
  expect(rows[0]).toHaveTextContent("In force");
  expect(rows[1]).toHaveTextContent("Trainer Lesson 15");
  expect(rows[1]).toHaveTextContent("Ended");
  expect(listReads()[0][0]).toBe(`${LIST}?limit=50`);
  await userEvent.selectOptions(screen.getByLabelText("State"), "ended");
  await waitFor(() => expect(listReads().at(-1)[0]).toBe(`${LIST}?limit=50&state=ended`));
});

test("Next and Previous page by the server's cursor", async () => {
  const cursor = "2027-01-10T09:30:00.000000Z|comp_user_2";
  listAnswer = (url) => (url.includes("cursor=") ? { items: [trainerPeriod], next_cursor: null } : { items: [barnPeriod], next_cursor: cursor });
  await openTab();
  await screen.findByRole("button", { name: /barn_1/ });
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() => expect(listReads().at(-1)[0]).toBe(`${LIST}?limit=50&cursor=${encodeURIComponent(cursor)}`));
  expect(await screen.findByRole("button", { name: /user_2/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  await waitFor(() => expect(listReads().at(-1)[0]).toBe(`${LIST}?limit=50`));
});

test("one free period's record: its end, who gave it, the payment gate's note and its history; focus goes to its title and back", async () => {
  const detail = await openRecord();
  const title = within(detail).getByRole("heading");
  expect(title).toHaveTextContent("Starter Barn · barn_1");
  expect(title).toHaveFocus();
  expect(detail).toHaveTextContent("In force until Mar 1, 2027, 5:00 PM UTC");
  expect(detail).toHaveTextContent("Given by admin_1");
  expect(detail).toHaveTextContent("Pilot facility, free through the spring");
  expect(within(detail).getByTestId(tid("gate-note"))).toHaveTextContent(NOTE);
  const steps = within(within(detail).getByRole("region", { name: "Free period history" })).getAllByRole("row").slice(1);
  expect(steps.map((row) => row.textContent)).toEqual([
    expect.stringContaining("Given"), expect.stringContaining("End moved later"),
  ]);
  expect(steps[1]).toHaveTextContent("Second phase of the pilot");
  expect(detail).not.toHaveTextContent("Only the first");
  await userEvent.click(within(detail).getByRole("button", { name: "Close" }));
  expect(screen.queryByTestId(tid("detail"))).toBeNull();
  expect(screen.getByRole("button", { name: /barn_1/ })).toHaveFocus();
});

test("an ended free period offers no change and no end, and says when its history is cut short", async () => {
  const detail = await openRecord(trainerPeriod);
  expect(detail).toHaveTextContent("Ended by admin_2");
  expect(detail).toHaveTextContent("The pilot finished early");
  expect(within(detail).queryByTestId(tid("gate-note"))).toBeNull();
  expect(detail).toHaveTextContent("Only the first 500 entries are shown");
  expect(within(detail).queryByTestId(tid("end-date"))).toBeNull();
  expect(within(detail).queryByTestId(tid("end"))).toBeNull();
});

test("an administrator who is not a super admin sees no write controls", async () => {
  mockUser = { id: "admin-2", platform_role: "billing_admin" };
  const detail = await openRecord();
  expect(screen.queryByTestId(tid("grant"))).toBeNull();
  expect(within(detail).queryByTestId(tid("end-date"))).toBeNull();
  expect(within(detail).queryByTestId(tid("end"))).toBeNull();
  expect(screen.getByTestId(tid("read-only"))).toHaveTextContent("Only a super admin can give, change or end a free period, or set up an account.");
});

test("giving one sends the plan, the barn, the end in UTC and the reason, then reads the list again", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, free_period: { ...barnPeriod, id: "comp_barn_9", barn_id: "barn_9",
    ends_at: "2027-05-01T08:15:00.000000+00:00" } } });
  await openTab();
  await screen.findByRole("button", { name: /barn_1/ });
  const form = await fillGrant();
  await press(form, "Review");
  expect(form).toHaveTextContent("Starter Barn for barn barn_9, ending May 1, 2027, 8:15 AM UTC");
  const before = listReads().length;
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("Given: Starter Barn for barn barn_9, ending May 1, 2027, 8:15 AM UTC."));
  expect(sent(0)).toEqual({ url: LIST, body: { plan_tier_code: "starter_barn", barn_id: "barn_9", ends_at: "2027-05-01T08:15:00Z",
    reason: "Pilot facility for the spring" } });
  await waitFor(() => expect(listReads().length).toBe(before + 1));
  expect(within(form).getByLabelText("Reason")).toHaveValue("");
});

test("a barn plan can go to a barn owner with no barn yet, and a trainer plan only to a user", async () => {
  api.post.mockResolvedValue({ data: { ok: true, free_period: barnPeriod } });
  await openTab();
  let form = await fillGrant({ to: "owner", id: "user_7" });
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(sent(0).body).toEqual(expect.objectContaining({ user_id: "user_7" }));
  expect(sent(0).body).not.toHaveProperty("barn_id");
  form = screen.getByTestId(tid("grant"));
  await userEvent.selectOptions(within(form).getByLabelText("Plan"), "trainer_no_lesson");
  expect(within(form).queryByLabelText(/^A barn \(/)).toBeNull();
  expect(within(form).getByLabelText("User id")).toBeInTheDocument();
});

test("the review refuses a short reason or a missing end, and sends nothing", async () => {
  await openTab();
  const form = await fillGrant({ reason: "Too short" });
  await press(form, "Review");
  expect(within(form).getByRole("alert")).toHaveTextContent("The reason needs 10 to 500 characters.");
  await userEvent.clear(within(form).getByLabelText("Ends (UTC)"));
  await userEvent.type(within(form).getByLabelText("Reason"), " and longer");
  await press(form, "Review");
  expect(within(form).getByRole("alert")).toHaveTextContent("Choose when it ends.");
  expect(within(form).queryByRole("button", { name: "Send" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a step-up refusal keeps the request, and Send Again sends the same body", async () => {
  api.post.mockRejectedValueOnce(stepUp).mockResolvedValueOnce({ data: { ok: true, free_period: barnPeriod } });
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent(
    "Enter your authenticator code in the box that opened, then press Send Again. Nothing was sent yet."));
  await press(form, "Send Again");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(sent(1)).toEqual(sent(0));
});

test("an answer that was lost keeps the request and its fields as they were; Send Again sends it unchanged and says the server's no-op", async () => {
  api.post.mockRejectedValueOnce(lost)
    .mockResolvedValueOnce({ data: { ok: true, noop: true, free_period: barnPeriod } });
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("The answer was lost, so it may or may not have been given."));
  expect(within(form).getByLabelText("Reason")).toBeDisabled();
  expect(within(form).getByLabelText("Plan")).toBeDisabled();
  expect(within(form).queryByRole("button", { name: "Change" })).toBeNull();   // its request cannot be changed now
  expect(within(form).getByLabelText("Reason")).toHaveValue("Pilot facility for the spring");
  await press(form, "Send Again");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("Nothing changed: this free period was already given."));
  expect(sent(1)).toEqual(sent(0));
  expect(within(form).getByLabelText("Reason")).not.toBeDisabled();
});

test("moving the end sends the new end and the reason, and says which way it moved", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, change: "shorten", free_period: { ...barnPeriod, ends_at: "2027-02-01T00:00:00.000000+00:00" } } });
  const detail = await openRecord();
  const form = within(detail).getByTestId(tid("end-date"));
  await userEvent.type(within(form).getByLabelText("New end (UTC)"), "2027-02-01T00:00");
  await userEvent.type(within(form).getByLabelText("Reason"), "The pilot ends a month sooner");
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("The end moved sooner, to Feb 1, 2027, 12:00 AM UTC."));
  expect(sent(0)).toEqual({ url: `${detailUrl(barnPeriod.id)}/end-date`,
    body: { ends_at: "2027-02-01T00:00:00Z", reason: "The pilot ends a month sooner" } });
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === detailUrl(barnPeriod.id)).length).toBe(2));
});

test("ending it now sends the reason; a refusal is shown in the server's words and the request can be changed", async () => {
  api.post.mockRejectedValueOnce(coded(409, "free_period_changed"));
  const detail = await openRecord();
  const form = within(detail).getByTestId(tid("end"));
  await userEvent.type(within(form).getByLabelText("Reason"), "The pilot finished early");
  await press(form, "Review");
  await press(form, "End It Now");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("server words for free_period_changed"));
  expect(sent(0)).toEqual({ url: `${detailUrl(barnPeriod.id)}/end`, body: { reason: "The pilot finished early" } });
  expect(within(form).getByLabelText("Reason")).not.toBeDisabled();
});

test("an unconfirmed write (503) is a lost answer, not a refusal", async () => {
  api.post.mockRejectedValueOnce(unconfirmed);
  const detail = await openRecord();
  const form = within(detail).getByTestId(tid("end"));
  await userEvent.type(within(form).getByLabelText("Reason"), "The pilot finished early");
  await press(form, "Review");
  await press(form, "End It Now");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("The answer was lost, so it may or may not have ended."));
  expect(within(form).getByRole("button", { name: "Send Again" })).toBeInTheDocument();
});

test("an answer that arrives after the tab was left is still shown when it is opened again", async () => {
  let answer;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await userEvent.click(screen.getByTestId("admin-billing-tab-payments"));
  await act(async () => { answer({ data: { ok: true, free_period: { ...barnPeriod, barn_id: "barn_9" } } }); });
  await userEvent.click(screen.getByTestId("admin-billing-tab-free-periods"));
  expect(noticeOf(await screen.findByTestId(tid("grant")))).toHaveTextContent("Given: Starter Barn for barn barn_9");
});

test("after a step-up refusal, Change lets the request be edited, and what is reviewed is what is sent", async () => {
  api.post.mockRejectedValueOnce(stepUp).mockResolvedValueOnce({ data: { ok: true, free_period: barnPeriod } });
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("Nothing was sent yet."));
  await press(form, "Change");
  await userEvent.clear(within(form).getByLabelText("Reason"));
  await userEvent.type(within(form).getByLabelText("Reason"), "A different reason for the pilot");
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(sent(1).body.reason).toBe("A different reason for the pilot");
});

test("a refusal after a lost answer leaves the request as possibly written, and the list is read again", async () => {
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(coded(422, "free_period_end_not_future"));
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("may or may not have been given"));
  const before = listReads().length;
  await press(form, "Send Again");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("server words for free_period_end_not_future"));
  expect(noticeOf(form)).toHaveTextContent("The request before may still have been given");
  expect(within(form).getByLabelText("Reason")).toBeDisabled();
  expect(within(form).getByRole("button", { name: "Discard" })).toBeInTheDocument();
  await waitFor(() => expect(listReads().length).toBeGreaterThan(before));
});

test("a step-up after a lost answer does not say that nothing was sent", async () => {
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(stepUp);
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("may or may not have been given"));
  await press(form, "Send Again");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("Enter your authenticator code"));
  expect(noticeOf(form)).not.toHaveTextContent("Nothing was sent yet");
  expect(noticeOf(form)).toHaveTextContent("The request before may still have been given");
  expect(within(form).getByLabelText("Reason")).toBeDisabled();
});

test("a request that was never sent says why, and nothing is locked", async () => {
  api.post.mockRejectedValueOnce(Object.assign(new Error("The signed-in session changed in another tab. Reload to confirm your access."),
    { notSent: true }));
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("The signed-in session changed in another tab. Reload to confirm your access."));
  expect(noticeOf(form)).not.toHaveTextContent("may or may not");
  expect(within(form).getByLabelText("Reason")).not.toBeDisabled();
});

test("a lost answer can be discarded: nothing more is sent and the request can be changed", async () => {
  api.post.mockRejectedValueOnce(lost);
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("may or may not have been given"));
  await press(form, "Discard");
  expect(noticeOf(form)).toHaveTextContent("Not sent again. It may have been given: check the list below before giving it again.");
  expect(within(form).getByLabelText("Reason")).not.toBeDisabled();
  expect(within(form).getByLabelText("Reason")).toHaveValue("Pilot facility for the spring");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("after ending it, the record shows it ended and keeps the answer's words", async () => {
  const endedNow = { ...barnPeriod, status: "canceled", state: "ended", canceled_at: "2026-12-19T09:00:00.000000+00:00",
    comp_ended_by: "admin-1", comp_end_reason: "The pilot finished early" };
  api.post.mockImplementationOnce(() => {
    records[detailUrl(barnPeriod.id)] = { free_period: endedNow, history, history_complete: true };
    return Promise.resolve({ data: { ok: true, free_period: endedNow } });
  });
  const detail = await openRecord();
  const form = within(detail).getByTestId(tid("end"));
  await userEvent.type(within(form).getByLabelText("Reason"), "The pilot finished early");
  await press(form, "Review");
  await press(form, "End It Now");
  await waitFor(() => expect(screen.getByTestId(tid("detail"))).toHaveTextContent("Ended by admin-1"));
  expect(screen.getByTestId(tid("detail"))).toHaveTextContent(
    "Ended now. If it was still the workspace's plan, the workspace is on the free plan.");
  expect(within(screen.getByTestId(tid("detail"))).queryByTestId(tid("end"))).toBeNull();
});

test("an active free period past its end is labelled so, and its two writes say what they do", async () => {
  const pastEnd = { ...barnPeriod, id: "comp_barn_3", barn_id: "barn_3", state: "ended" };
  listAnswer = () => ({ items: [pastEnd], next_cursor: null });
  records[detailUrl(pastEnd.id)] = { free_period: pastEnd, history: [], history_complete: true };
  await openTab();
  const row = within(await screen.findByRole("region", { name: "Free periods table" })).getAllByRole("row")[1];
  expect(row).toHaveTextContent("Past its end");
  await userEvent.click(screen.getByRole("button", { name: /barn_3/ }));
  const detail = await screen.findByTestId(tid("detail"));
  await waitFor(() => expect(detail).toHaveTextContent("Past its end, Mar 1, 2027, 5:00 PM UTC"));
  const move = within(detail).getByTestId(tid("end-date"));
  await userEvent.type(within(move).getByLabelText("New end (UTC)"), "2027-06-01T00:00");
  await userEvent.type(within(move).getByLabelText("Reason"), "Reopened for the second phase");
  await press(move, "Review");
  expect(move).toHaveTextContent("It reopens: its end, Mar 1, 2027, 5:00 PM UTC, has passed. The new end is Jun 1, 2027, 12:00 AM UTC.");
  const end = within(detail).getByTestId(tid("end"));
  await userEvent.type(within(end).getByLabelText("Reason"), "Closing the pilot record");
  await press(end, "Review");
  expect(end).toHaveTextContent("Its end, Mar 1, 2027, 5:00 PM UTC, has already passed. This records it as ended now.");
});

test("seconds in the end are dropped: the route gets the minute, in UTC", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, free_period: barnPeriod } });
  await openTab();
  const form = await fillGrant({ ends: "2027-05-01T08:15:30" });
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(sent(0).body.ends_at).toBe("2027-05-01T08:15:00Z");
});

test("a list read that fails after a grant keeps the grant's answer on the page", async () => {
  let fail = false;
  listAnswer = () => (fail ? coded(500, "boom") : { items: [barnPeriod], next_cursor: null });
  api.post.mockImplementationOnce(() => { fail = true; return Promise.resolve({ data: { ok: true, free_period: barnPeriod } }); });
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  await press(form, "Send");
  expect(await screen.findByRole("alert")).toHaveTextContent("server words for boom");
  expect(noticeOf(screen.getByTestId(tid("grant")))).toHaveTextContent("Given: Starter Barn for barn barn_1");
});

test("Review, Change and Send each leave focus on the button that replaces them", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, free_period: barnPeriod } });
  await openTab();
  const form = await fillGrant();
  await press(form, "Review");
  expect(within(form).getByRole("button", { name: "Send" })).toHaveFocus();
  await press(form, "Change");
  expect(within(form).getByRole("button", { name: "Review" })).toHaveFocus();
  await press(form, "Review");
  await press(form, "Send");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("Given:"));
  expect(within(form).getByRole("button", { name: "Review" })).toHaveFocus();
});

test("the tab, the headings and the buttons are in Title Case; states, steps and sentences are not", async () => {
  api.post.mockRejectedValueOnce(lost);
  render(<AdminBilling />);
  expect(screen.getByTestId("admin-billing-tab-free-periods")).toHaveTextContent(/^Free Periods$/);
  await userEvent.click(screen.getByTestId("admin-billing-tab-free-periods"));
  const form = await fillGrant();
  expect(within(form).getByText("Give a Free Period")).toBeInTheDocument();
  await press(form, "Review");
  await press(form, "Send");
  expect(await within(form).findByRole("button", { name: "Send Again" })).toBeInTheDocument();
  expect(noticeOf(form)).toHaveTextContent("Press Send Again: it sends the same request");
  await userEvent.click(screen.getByRole("button", { name: /barn_1/ }));
  const detail = await screen.findByTestId(tid("detail"));
  await waitFor(() => expect(detail).toHaveTextContent("In force until"));
  expect(within(detail).getByText("Move Its End")).toBeInTheDocument();
  const end = within(detail).getByTestId(tid("end"));
  expect(within(end).getByText("End It Now")).toBeInTheDocument();
  await userEvent.type(within(end).getByLabelText("Reason"), "The pilot finished early");
  await press(end, "Review");
  expect(within(end).getByRole("button", { name: "End It Now" })).toBeInTheDocument();
});

// --- free-period slice 2: an account set up with a free period, and its set-up link sent again ----------------------

async function fillSetUp({ name = "Spring Meadow Farm", email = "owner@spring-meadow.com", kind = "facility",
  plan = "starter_barn", ends = "2027-05-01T08:15", reason = "Pilot facility for the spring" } = {}) {
  const form = await screen.findByTestId(tid("set-up"));
  await userEvent.type(within(form).getByLabelText("Name"), name);
  await userEvent.type(within(form).getByLabelText("Email"), email);
  if (kind === "trainer") await userEvent.click(within(form).getByLabelText("A trainer"));
  await userEvent.selectOptions(within(form).getByLabelText("Plan"), plan);
  await userEvent.type(within(form).getByLabelText("Ends (UTC)"), ends);
  await userEvent.type(within(form).getByLabelText("Reason"), reason);
  return form;
}

test("setting up an account sends its name, address, kind, plan, end in UTC and reason, and says the link was sent", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, free_period: { ...barnPeriod, ends_at: "2027-05-01T08:15:00.000000+00:00" },
    account: { id: "new-1", email: "owner@spring-meadow.com", link_sent: true } } });
  await openTab();
  const form = await fillSetUp();
  expect(within(form).getByText("Set Up Account", { selector: "div" })).toBeInTheDocument();
  await press(form, "Review");
  expect(form).toHaveTextContent("Starter Barn for owner@spring-meadow.com, a facility, ending May 1, 2027, 8:15 AM UTC.");
  await press(form, "Set Up Account");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent(
    "Set up: owner@spring-meadow.com, on Starter Barn until May 1, 2027, 8:15 AM UTC. A link to set a password was sent."));
  expect(sent(0)).toEqual({ url: `${LIST}/set-up`, body: { full_name: "Spring Meadow Farm", email: "owner@spring-meadow.com",
    kind: "facility", plan_tier_code: "starter_barn", ends_at: "2027-05-01T08:15:00Z", reason: "Pilot facility for the spring" } });
});

test("a trainer is offered only the trainer plans, and a facility only the barn plans", async () => {
  await openTab();
  const form = await screen.findByTestId(tid("set-up"));
  const options = () => within(within(form).getByLabelText("Plan")).getAllByRole("option").map((o) => o.value);
  expect(options()).toEqual(["starter_barn", "advanced_barn", "elite_barn"]);
  await userEvent.click(within(form).getByLabelText("A trainer"));
  expect(options()).toEqual(["trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"]);
});

test("a trainer set-up sends the trainer kind and the trainer plan chosen", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, free_period: { ...trainerPeriod, status: "active", state: "in_force" },
    account: { id: "new-2", email: "robin@trainers.com", link_sent: true } } });
  await openTab();
  const form = await fillSetUp({ name: "Robin Trainer", email: "robin@trainers.com", kind: "trainer", plan: "trainer_lesson_15" });
  await press(form, "Review");
  expect(form).toHaveTextContent("Trainer Lesson 15 for robin@trainers.com, a trainer, ending May 1, 2027, 8:15 AM UTC.");
  await press(form, "Set Up Account");
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(sent(0).body).toMatchObject({ kind: "trainer", plan_tier_code: "trainer_lesson_15", full_name: "Robin Trainer" });
});

test.each([
  [{ name: "" }, "Enter the account's name."],
  [{ email: "not-an-address" }, "Enter the account's email address."],
  [{ ends: "" }, "Choose when it ends."],
  [{ reason: "Too short" }, "The reason needs 10 to 500 characters."],
])("a set-up missing what it needs says so and sends nothing: %j", async (missing, problem) => {
  await openTab();
  const values = { name: "Spring Meadow Farm", email: "owner@spring-meadow.com", ends: "2027-05-01T08:15", reason: "Pilot facility for the spring", ...missing };
  const form = await screen.findByTestId(tid("set-up"));
  for (const [labelText, key] of [["Name", "name"], ["Email", "email"], ["Ends (UTC)", "ends"], ["Reason", "reason"]]) {
    if (values[key]) await userEvent.type(within(form).getByLabelText(labelText), values[key]);
  }
  await press(form, "Review");
  expect(within(form).getByRole("alert")).toHaveTextContent(problem);
  expect(within(form).queryByRole("button", { name: "Set Up Account" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a set-up whose link the mail service refused says how to send it again", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true, free_period: barnPeriod,
    account: { id: "new-1", email: "owner@spring-meadow.com", link_sent: false } } });
  await openTab();
  const form = await fillSetUp();
  await press(form, "Review");
  await press(form, "Set Up Account");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent(
    "The link to set a password was not sent: open its record and use Resend Set-Up Link."));
});

test("a set-up whose answer was lost keeps its request, and a 409 for the address sent again says it may have been set up", async () => {
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(coded(409, "free_period_set_up_account_exists"));
  await openTab();
  const form = await fillSetUp();
  await press(form, "Review");
  await press(form, "Set Up Account");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("The answer was lost, so it may or may not have been set up."));
  expect(within(form).getByLabelText("Email")).toBeDisabled();
  await press(form, "Send Again");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("server words for free_period_set_up_account_exists"));
  expect(noticeOf(form)).toHaveTextContent("The request before may still have set it up: check the list below.");
  expect(sent(1)).toEqual(sent(0));
});

test("a record whose holder has still to set a password offers Resend Set-Up Link, and it says the link was sent", async () => {
  records[detailUrl(barnPeriod.id)] = { free_period: barnPeriod, history, history_complete: true, set_up_link_pending: true };
  api.post.mockResolvedValueOnce({ data: { ok: true, account: { id: "user_1", email: "owner@spring-meadow.com", link_sent: true } } });
  const detail = await openRecord();
  const form = within(detail).getByTestId(tid("set-up-link"));
  await press(form, "Review");
  expect(form).toHaveTextContent("A new link to set a password goes to the account's address. The one sent before stops working.");
  await press(form, "Resend Set-Up Link");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("A new link to set a password was sent to owner@spring-meadow.com."));
  expect(sent(0)).toEqual({ url: `${detailUrl(barnPeriod.id)}/set-up-link`, body: {} });
});

test("a link sent again whose answer was lost says so, and Send Again sends a new one", async () => {
  records[detailUrl(barnPeriod.id)] = { free_period: barnPeriod, history, history_complete: true, set_up_link_pending: true };
  api.post.mockRejectedValueOnce(lost)
    .mockResolvedValueOnce({ data: { ok: true, account: { id: "user_1", email: "owner@spring-meadow.com", link_sent: false } } });
  const detail = await openRecord();
  const form = within(detail).getByTestId(tid("set-up-link"));
  await press(form, "Review");
  await press(form, "Resend Set-Up Link");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent(
    "The answer was lost, so a link may or may not have been sent. Press Send Again: it sends a new link, and any sent before stops working."));
  await press(form, "Send Again");
  await waitFor(() => expect(noticeOf(form)).toHaveTextContent("The link was not sent: the mail service did not take it. The link sent before still works. Try again later."));
  expect(sent(1)).toEqual(sent(0));
});

test.each([
  ["once a password is set", { set_up_link_pending: false }, {}],
  ["while the record does not say", {}, {}],
  ["once the free period was ended", { set_up_link_pending: true }, { status: "canceled", state: "ended", canceled_at: "2026-12-19T09:00:00.000000+00:00" }],
  ["once its end has passed", { set_up_link_pending: true }, { state: "ended" }],
])("no Resend Set-Up Link %s", async (_, read, change) => {
  records[detailUrl(barnPeriod.id)] = { free_period: { ...barnPeriod, ...change }, history, history_complete: true, ...read };
  const detail = await openRecord();
  await waitFor(() => expect(within(detail).getByRole("heading")).toHaveTextContent("Starter Barn · barn_1"));
  expect(within(detail).queryByTestId(tid("set-up-link"))).toBeNull();
});

test("a reader who is not a super admin is offered no set-up and no resend", async () => {
  mockUser = { id: "admin-2", platform_role: "billing_admin" };
  records[detailUrl(barnPeriod.id)] = { free_period: barnPeriod, history, history_complete: true, set_up_link_pending: true };
  const detail = await openRecord();
  await waitFor(() => expect(within(detail).getByRole("heading")).toHaveTextContent("Starter Barn · barn_1"));
  expect(screen.queryByTestId(tid("set-up"))).toBeNull();
  expect(within(detail).queryByTestId(tid("set-up-link"))).toBeNull();
});

test("the history names a set-up and a link sent again", async () => {
  records[detailUrl(barnPeriod.id)] = { free_period: barnPeriod, history_complete: true, history: [
    { id: "ba_3", action: "free_period.set_up", previous_ends_at: null, ends_at: barnPeriod.ends_at, reason: "Pilot",
      performed_by: "admin_1", created_at: barnPeriod.comped_at },
    { id: "ba_4", action: "free_period.set_up_link", previous_ends_at: barnPeriod.ends_at, ends_at: barnPeriod.ends_at,
      reason: "Set-up link sent again", performed_by: "admin_1", created_at: "2026-12-15T12:00:00.000000+00:00" },
  ] };
  const detail = await openRecord();
  const steps = within(within(detail).getByRole("region", { name: "Free period history" })).getAllByRole("row").slice(1);
  // The What column, not the row: the server's reason for a link sent again is the same words.
  const what = (row) => within(row).getAllByRole("cell")[1];
  expect(what(steps[0])).toHaveTextContent(/^Set up with a free period$/);
  expect(what(steps[1])).toHaveTextContent(/^Set-up link sent again$/);
});
