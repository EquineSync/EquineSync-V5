import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminEmergencyAccess from "./AdminEmergencyAccess";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import { api } from "../../lib/api";
import { toast } from "sonner";
import { canSeeAdminSection } from "../../lib/permissions";

let mockUser;
const drafts = {};
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const BASE = "/admin/break-glass/grants";
const SOON = "2099-01-01T01:00:00+00:00";
const open = { id: "g-open", barn_id: "b1", barn_name: "Willow", reason: "Colic at night", status: "open", expires_at: SOON,
  operator_user_id: "me", review_status: "pending", review_due_at: SOON, reads: 2 };
const closed = { ...open, id: "g-closed", status: "closed", closed_at: "2026-11-01T01:00:00+00:00" };
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Confirm" } } };
const draft = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (f) => f() };

const serve = (items, failure) => api.get.mockImplementation((url) => {
  if (url !== BASE) return Promise.resolve({ data: { source_version: "source" } });
  return failure ? Promise.reject(failure) : Promise.resolve({ data: { items } });
});
const show = () => render(<MemoryRouter><AdminEmergencyAccess /></MemoryRouter>);
const fill = (barn, reason) => {
  fireEvent.change(screen.getByTestId("emergency-access-barn"), { target: { value: barn } });
  fireEvent.change(screen.getByTestId("emergency-access-reason"), { target: { value: reason } });
};

beforeEach(() => {
  jest.clearAllMocks();
  Object.keys(drafts).forEach((key) => delete drafts[key]);
  mockUser = { id: "me", platform_role: "super_admin" };
  useProtectedDraft.mockImplementation((options) => { drafts[options.subjectId] = options; return draft; });
  serve([]);
});

test("a super admin opens access for one barn with a reason, and the list refreshes", async () => {
  api.post.mockResolvedValue({ data: open });
  show();
  await screen.findByTestId("emergency-access-submit");
  fill(" b1 ", "Colic at night");
  serve([open]);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await screen.findByTestId("emergency-grant-g-open");
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe(BASE);
  expect(body).toEqual({ barn_id: "b1", reason: "Colic at night" });
  await waitFor(() => expect(screen.getByTestId("emergency-access-reason")).toHaveValue(""));
  expect(draft.complete).toHaveBeenCalledTimes(1);   // the finished text doesn't come back on the next visit
});

test("a step-up refusal keeps what was typed, says what to do, and sends nothing again", async () => {
  api.post.mockRejectedValue(stepUp);
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  expect(await screen.findByTestId("emergency-access-notice")).toHaveTextContent("Nothing was opened yet");
  expect(screen.getByTestId("emergency-access-reason")).toHaveValue("Colic at night");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(toast.error).not.toHaveBeenCalled();
  expect(draft.complete).not.toHaveBeenCalled();
});

test.each([["no answer", new Error("Network Error")], ["a 502", { response: { status: 502, data: {} } }]])(
  "with %s the outcome isn't called a failure, and nothing is cleared or sent again", async (_name, failure) => {
    api.post.mockRejectedValue(failure);
    show();
    await screen.findByTestId("emergency-access-submit");
    fill("b1", "Colic at night");
    const reads = api.get.mock.calls.filter(([url]) => url === BASE).length;
    fireEvent.click(screen.getByTestId("emergency-access-submit"));
    expect(await screen.findByTestId("emergency-access-notice")).toHaveTextContent("couldn't confirm");
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === BASE).length).toBe(reads + 1));   // read again first
    expect(screen.getByTestId("emergency-access-reason")).toHaveValue("Colic at night");
    expect(toast.error).not.toHaveBeenCalled();
    expect(draft.complete).not.toHaveBeenCalled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

test("the action stays off until the list has been read again", async () => {
  let finish;
  show();
  await screen.findByTestId("emergency-access-submit");
  api.get.mockImplementation((url) => (url === BASE ? new Promise((r) => { finish = r; }) : Promise.resolve({ data: {} })));
  api.post.mockRejectedValue(new Error("Network Error"));
  fill("b1", "Colic at night");
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await screen.findByTestId("emergency-access-notice");
  expect(screen.getByTestId("emergency-access-submit")).toBeDisabled();
  await act(async () => finish({ data: { items: [] } }));
  expect(screen.getByTestId("emergency-access-submit")).not.toBeDisabled();
});

test("a list that can't be read after an unconfirmed write keeps the actions off until it can", async () => {
  api.post.mockRejectedValue(new Error("Network Error"));
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  serve([], { response: { status: 500 } });
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await screen.findByTestId("emergency-access-error");
  expect(screen.getByTestId("emergency-access-notice")).toHaveTextContent("couldn't confirm");
  expect(screen.getByTestId("emergency-access-submit")).toBeDisabled();
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  expect(api.post).toHaveBeenCalledTimes(1);
  serve([]);
  fireEvent.click(screen.getByTestId("emergency-access-retry"));
  await waitFor(() => expect(screen.getByTestId("emergency-access-submit")).not.toBeDisabled());
});

test("the draft is finished before the list can take its form away", async () => {
  serve([closed]);
  const reviewed = { ...closed, review_status: "reviewed", review_summary: "Read the colic notes for the vet" };
  api.post.mockImplementation(async () => { serve([reviewed]); return { data: {} }; });
  let readsWhenFinished = null;
  const reads = () => api.get.mock.calls.filter(([url]) => url === BASE).length;
  draft.complete.mockImplementationOnce(async () => {
    readsWhenFinished = reads();
    expect(screen.getByTestId("emergency-review-summary")).toBeInTheDocument();
    return true;
  });
  show();
  fireEvent.click(await screen.findByTestId("emergency-review-g-closed"));
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "Read the colic notes for the vet" } });
  const before = reads();
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(screen.queryByTestId("emergency-review-summary")).toBeNull());
  expect(readsWhenFinished).toBe(before);
  expect(reads()).toBe(before + 1);
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("emergency-access-list-focus")).toHaveFocus();   // the button pressed has gone
});

test("a write whose answer was lost but the list shows is finished, and isn't left to send twice", async () => {
  api.post.mockRejectedValue(new Error("Network Error"));
  show();
  await screen.findByTestId("emergency-access-submit");
  fill(" b1 ", "Colic at night");
  serve([open]);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await waitFor(() => expect(screen.getByTestId("emergency-access-notice")).toHaveTextContent("That's done"));
  await waitFor(() => expect(screen.getByTestId("emergency-access-reason")).toHaveValue(""));
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(1);
});

const reviewedBy = (summary) => ({ ...closed, review_status: "reviewed", review_summary: summary });
const writeReview = async (text = "Read the colic notes for the vet") => {
  fireEvent.click(await screen.findByTestId("emergency-review-g-closed"));
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: text } });
};
const noteFormWhenFinished = () => {
  const seen = { form: null };
  draft.complete.mockImplementationOnce(async () => { seen.form = screen.queryByTestId("emergency-review-summary"); return true; });
  return seen;
};

test("a review someone else recorded first finishes this draft, says so, and shows no refusal", async () => {
  serve([closed]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This review is already recorded." } } });
  const seen = noteFormWhenFinished();
  show();
  await writeReview();
  serve([reviewedBy("Their own summary of what was read")]);
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(screen.queryByTestId("emergency-review-summary")).toBeNull());
  expect(seen.form).not.toBeNull();                        // finished while the form was still here to do it
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("emergency-access-notice")).toHaveTextContent("Someone else recorded this review first");
  expect(toast.error).not.toHaveBeenCalled();
});

test("a lost answer settled by Try again finishes the draft, with the form still here", async () => {
  serve([closed]);
  api.post.mockRejectedValue(new Error("Network Error"));
  const seen = noteFormWhenFinished();
  show();
  await writeReview();
  serve([], { response: { status: 500 } });
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await screen.findByTestId("emergency-access-error");
  expect(draft.complete).not.toHaveBeenCalled();
  serve([reviewedBy("Read the colic notes for the vet")]);
  fireEvent.click(screen.getByTestId("emergency-access-retry"));
  await waitFor(() => expect(screen.queryByTestId("emergency-review-summary")).toBeNull());
  expect(seen.form).not.toBeNull();
  expect(draft.complete).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("emergency-access-notice")).toHaveTextContent("That's done");
});

test("a read another action asked for still finishes a form the list takes away", async () => {
  serve([closed, open]);
  api.post.mockResolvedValue({ data: {} });
  const seen = noteFormWhenFinished();
  show();
  await writeReview();
  serve([reviewedBy("Their own summary of what was read")]);    // reviewed by someone else; my own grant closes
  fireEvent.click(screen.getByTestId("emergency-close-g-open"));
  await waitFor(() => expect(screen.queryByTestId("emergency-review-summary")).toBeNull());
  expect(seen.form).not.toBeNull();
  expect(draft.complete).toHaveBeenCalledTimes(1);
});

test("Review can't move to another grant while a write is out", async () => {
  const other = { ...closed, id: "g-other", barn_name: "Oak" };
  serve([closed, other]);
  let answer;
  api.post.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  show();
  await writeReview();
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(screen.getByTestId("emergency-review-g-other")).toBeDisabled());
  serve([reviewedBy("Read the colic notes for the vet"), other]);
  await act(async () => answer({ data: {} }));
  await waitFor(() => expect(screen.getByTestId("emergency-review-g-other")).not.toBeDisabled());
});

test.each([
  ["still opening, which can fail", { ...open, status: "pending_audit" }],
  ["another barn", { ...open, barn_id: "b2" }],
  ["another reason", { ...open, reason: "A different emergency" }],
  ["another operator", { ...open, operator_user_id: "someone-else" }],
  ["closed", { ...open, status: "closed" }],
])("a lost answer isn't called done on a near match: %s", async (_name, row) => {
  api.post.mockRejectedValue(new Error("Network Error"));
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  serve([row]);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await screen.findByTestId(`emergency-grant-${row.id}`);
  expect(screen.getByTestId("emergency-access-notice")).toHaveTextContent("couldn't confirm");
  expect(screen.getByTestId("emergency-access-reason")).toHaveValue("Colic at night");
  expect(draft.complete).not.toHaveBeenCalled();
});

test("a 409 the list doesn't settle shows the server's words", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You already have open emergency access." } } });
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  serve([{ ...open, barn_id: "b2" }]);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("You already have open emergency access."));
  expect(draft.complete).not.toHaveBeenCalled();
});

test("closing something already closed moves focus and shows no refusal", async () => {
  serve([open]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This access is already closed." } } });
  show();
  const button = await screen.findByTestId("emergency-close-g-open");
  serve([{ ...open, status: "closed" }]);
  fireEvent.click(button);
  await waitFor(() => expect(screen.getByTestId("emergency-access-notice")).toHaveTextContent("That's done"));
  expect(screen.getByTestId("emergency-access-list-focus")).toHaveFocus();
  expect(toast.error).not.toHaveBeenCalled();
});

test("a step-up refusal is never read as done, even with the same grant in the list", async () => {
  serve([open]);
  api.post.mockRejectedValue(stepUp);
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  expect(await screen.findByTestId("emergency-access-notice")).toHaveTextContent("Nothing was opened yet");
  expect(draft.complete).not.toHaveBeenCalled();
});

test("each list read reaches the sidebar, so a review clears the badge straight away", async () => {
  const seen = jest.fn();
  window.addEventListener("emergency-access:grants", seen);
  serve([closed]);
  show();
  await screen.findByTestId("emergency-grant-g-closed");
  expect(seen.mock.calls[0][0].detail).toEqual([closed]);
  api.post.mockResolvedValue({ data: {} });
  await writeReview();
  serve([reviewedBy("Read the colic notes for the vet")]);
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(seen.mock.calls.at(-1)[0].detail[0].review_status).toBe("reviewed"));
  window.removeEventListener("emergency-access:grants", seen);
});

test("a row says whether the barn was told, and who opened it", async () => {
  serve([{ ...closed, id: "g-told", owner_notified_at: "2026-11-01T01:00:00+00:00", notice_recipient_count: 2 },
    { ...closed, id: "g-gap", operator_user_id: "someone-else", owner_notified_at: "2026-11-01T01:00:00+00:00", notice_recipient_count: 0, notice_gap: true }]);
  show();
  expect(await screen.findByTestId("emergency-notice-g-told")).toHaveTextContent("2 people");
  expect(screen.getByTestId("emergency-grant-g-told")).toHaveTextContent("Opened by you");
  expect(screen.getByTestId("emergency-notice-g-gap")).toHaveTextContent("The barn wasn't told");
  expect(screen.getByTestId("emergency-grant-g-gap")).toHaveTextContent("Opened by someone-else");
});

test.each([
  ["a grant that never opened", { ...closed, id: "g-x", owner_notified_at: "2026-11-01T01:00:00+00:00", notice_skipped: "never_active", notice_recipient_count: 0 }, "this access never opened"],
  ["an open grant", { ...open, id: "g-x" }, "told once this closes"],
  ["a grant still opening", { ...open, id: "g-x", status: "pending_audit" }, "told once this closes"],
  ["a closed grant being notified", { ...closed, id: "g-x" }, "still going out"],
])("the notice line is true of %s", async (_name, row, words) => {
  serve([row]);
  show();
  expect(await screen.findByTestId("emergency-notice-g-x")).toHaveTextContent(words);
});

test("two grants on one barn have different names", async () => {
  serve([{ ...closed, id: "g-1", opened_at: "2026-11-01T01:00:00+00:00" }, { ...closed, id: "g-2", opened_at: "2026-11-02T01:00:00+00:00" }]);
  show();
  await screen.findByTestId("emergency-review-g-1");
  const names = ["g-1", "g-2"].map((id) => screen.getByTestId(`emergency-review-${id}`).getAttribute("aria-label"));
  expect(names[0]).not.toBe(names[1]);
});

test("a refusal from the server shows its words and keeps what was typed", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You already have open emergency access." } } });
  show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("You already have open emergency access."));
  expect(screen.getByTestId("emergency-access-reason")).toHaveValue("Colic at night");
});

test.each([["", "Colic at night"], ["b1", "abc"]])("nothing is sent without a barn and a reason (%s, %s)", async (barn, reason) => {
  show();
  await screen.findByTestId("emergency-access-submit");
  fill(barn, reason);
  fireEvent.click(screen.getByTestId("emergency-access-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(api.post).not.toHaveBeenCalled();
});

test("only the operator who opened a grant can close it", async () => {
  serve([open, { ...open, id: "g-theirs", operator_user_id: "someone-else" }]);
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("emergency-close-g-open"));
  await waitFor(() => expect(api.post.mock.calls[0][0]).toBe(`${BASE}/g-open/close`));
  expect(screen.queryByTestId("emergency-close-g-theirs")).toBeNull();
});

test("a closed grant is reviewed with a summary, and a short one isn't sent", async () => {
  serve([closed]);
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("emergency-review-g-closed"));
  expect(screen.getByTestId("emergency-review-summary")).toHaveFocus();
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "short" } });
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "Read the colic notes for the vet" } });
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe(`${BASE}/g-closed/review`);
  expect(api.post.mock.calls[0][1]).toEqual({ summary: "Read the colic notes for the vet" });
  await waitFor(() => expect(draft.complete).toHaveBeenCalledTimes(1));
});

test("a summary stays with its own grant: it never moves to another, in the page or from a draft", async () => {
  const other = { ...closed, id: "g-other", barn_name: "Oak" };
  serve([closed, other]);
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId("emergency-review-g-closed"));
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "About Willow only, nothing else" } });
  fireEvent.click(screen.getByTestId("emergency-review-g-other"));
  expect(screen.getByTestId("emergency-review-summary")).toHaveValue("");   // one form at a time, and the text didn't follow
  expect(drafts["g-closed"]).toBeTruthy();                                  // each grant has its own draft
  expect(drafts["g-other"]).toBeTruthy();
  act(() => drafts["g-other"].onRestore({ form: { summary: "Recovered for Oak" }, baseVersion: "new" }));
  expect(screen.getByTestId("emergency-review-summary")).toHaveValue("Recovered for Oak");
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe(`${BASE}/g-other/review`);
});

test("a form that can no longer be reviewed goes away once the list says so", async () => {
  serve([closed]);
  api.post.mockRejectedValue(new Error("Network Error"));
  show();
  fireEvent.click(await screen.findByTestId("emergency-review-g-closed"));
  fireEvent.change(screen.getByTestId("emergency-review-summary"), { target: { value: "Read the colic notes for the vet" } });
  serve([{ ...closed, review_status: "reviewed" }]);
  fireEvent.click(screen.getByTestId("emergency-review-submit"));
  await screen.findByTestId("emergency-access-notice");
  await waitFor(() => expect(screen.queryByTestId("emergency-review-summary")).toBeNull());
});

test("a failed load can be tried again", async () => {
  serve([], { response: { status: 500 } });
  show();
  await screen.findByTestId("emergency-access-error");
  serve([]);
  fireEvent.click(screen.getByTestId("emergency-access-retry"));
  expect(await screen.findByTestId("emergency-access-submit")).toBeInTheDocument();
});

test("another account signing in starts clean", async () => {
  const view = show();
  await screen.findByTestId("emergency-access-submit");
  fill("b1", "Colic at night");
  mockUser = { id: "someone-else", platform_role: "super_admin" };
  view.rerender(<MemoryRouter><AdminEmergencyAccess /></MemoryRouter>);
  expect(await screen.findByTestId("emergency-access-reason")).toHaveValue("");
});

test("an open grant and a reviewed one offer no review, and an overdue one says so", async () => {
  serve([open, { ...closed, id: "g-done", review_status: "reviewed", review_summary: "Checked the feed plan" },
    { ...closed, id: "g-late", review_due_at: "2026-01-01T00:00:00+00:00" }]);
  show();
  expect(await screen.findByTestId("emergency-grant-g-late")).toHaveTextContent("Review overdue");
  expect(screen.queryByTestId("emergency-review-g-open")).toBeNull();
  expect(screen.queryByTestId("emergency-review-g-done")).toBeNull();
  expect(screen.getByTestId("emergency-grant-g-done")).toHaveTextContent("Checked the feed plan");
});

test.each([[404, "emergency-access-off"], [403, "emergency-access-denied"], [500, "emergency-access-error"]])(
  "a %s shows no form and says why", async (status, testId) => {
    serve([], { response: { status } });
    show();
    expect(await screen.findByTestId(testId)).toBeInTheDocument();
    expect(screen.queryByTestId("emergency-access-submit")).toBeNull();
  });

test("the section is for a super admin only", () => {
  expect(canSeeAdminSection({ platform_role: "super_admin" }, "emergency_access")).toBe(true);
  for (const role of ["platform_admin", "support_admin", "billing_admin", "read_only_auditor"]) {
    expect(canSeeAdminSection({ platform_role: role }, "emergency_access")).toBe(false);
  }
});
