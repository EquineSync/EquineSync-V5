// The reviews of one payee's payout account and the form that records one (KycReviews), driven through the billing page:
// what the list says, who is offered the form, which key and body are sent, and what is said when the answer is not plain.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), put: jest.fn(), post: jest.fn() }, parseDate: (v) => new Date(v),
}));

import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";

const ROSTER = "/admin/billing/kyc/accounts";
const CASEY = "/admin/billing/kyc/accounts/individual/u1";
const SAM = "/admin/billing/kyc/accounts/practice/p2";
const roster = { items: [
  { kind: "individual", id: "u1", full_name: "Casey Vet", status: "eligible", payouts: {} },
  { kind: "practice", id: "p2", full_name: "Sam Practice", status: "eligible", payouts: {} },
] };
const casey = { id: "u1", full_name: "Casey Vet", status: "eligible", has_account: true, review_enabled: true, payouts: [], eligibility: {}, reviews: [] };
const sam = { ...casey, id: "p2", full_name: "Sam Practice" };
const filed = { id: "r1", outcome: "needs_follow_up", note: "Asked for a newer form", status_at_review: "pending_verification",
  reviewed_by: "admin-7", reviewed_by_platform_role: "billing_admin", created_at: "2026-12-10T15:00:00" };
const older = { ...filed, id: "r0", outcome: "escalate", note: "First look", status_at_review: "admin_hold", reviewed_by_platform_role: "super_admin", created_at: "2026-12-01T09:30:00" };

let accounts;
const coded = (status, code) => ({ response: { status, headers: {}, data: { detail: { code, message: `server words for ${code}` } } } });
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Privileged session refused." } } };
const lost = new Error("Network Error");
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const id = (name) => `admin-billing-kyc-review-${name}`;
const sent = (n) => { const [url, body, config] = api.post.mock.calls[n]; return { url, body, key: config.headers["Idempotency-Key"] }; };
const reads = (url) => api.get.mock.calls.filter(([u]) => u === url).length;
const notice = () => screen.getByTestId(id("notice"));
const note = () => screen.getByTestId(id("note"));
const button = () => screen.getByTestId(id("send"));

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
  accounts = { [CASEY]: casey, [SAM]: sam };
  api.get.mockImplementation((url) => {
    if (url === ROSTER) return Promise.resolve({ data: roster });
    if (accounts[url]) return accounts[url] instanceof Error ? Promise.reject(accounts[url]) : Promise.resolve({ data: accounts[url] });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
});

async function openCasey() {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
}
const fill = (outcome = "cleared", text = "Looked at the account") => {
  fireEvent.change(screen.getByTestId(id("outcome")), { target: { value: outcome } });
  fireEvent.change(note(), { target: { value: text } });
};
// Presses the button and waits until the answer, and the re-read that may follow it, are both in.
async function send() {
  await userEvent.click(button());
  await waitFor(() => expect(notice()).not.toBeEmptyDOMElement());
  await waitFor(() => expect(screen.queryByText("Reading the reviews…")).not.toBeInTheDocument());
}

test("the list shows each review in the server's order, newest first, and no reviewer's name or id", async () => {
  accounts[CASEY] = { ...casey, reviews: [filed, older] };
  await openCasey();
  const rows = within(screen.getByTestId("admin-billing-kyc-reviews-list")).getAllByRole("listitem").map((li) => li.textContent);
  expect(rows).toEqual([
    "Needs follow-up · Dec 10, 2026, 3:00 PMReviewer's role: billing admin · Account's status then: pending verificationAsked for a newer form",
    "Escalate · Dec 1, 2026, 9:30 AMReviewer's role: super admin · Account's status then: admin holdFirst look",
  ]);
  expect(screen.queryByTestId("admin-billing-kyc-reviews-more")).not.toBeInTheDocument();
});

test("an account with no reviews says so, and a full list says it is cut", async () => {
  await openCasey();
  expect(screen.getByTestId("admin-billing-kyc-reviews-none")).toHaveTextContent("No reviews recorded.");
  accounts[SAM] = { ...sam, reviews: Array.from({ length: 100 }, (_, n) => ({ ...filed, id: `r${n}` })) };
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  expect(await screen.findByTestId("admin-billing-kyc-reviews-more")).toHaveTextContent("Only the latest 100 reviews are shown.");
});

test.each([["false", false], ["absent", undefined]])(
  "the reviews are shown without the form when the server's flag is %s", async (_, flag) => {
    accounts[CASEY] = { ...casey, review_enabled: flag, override_enabled: true, reviews: [filed] };
    await openCasey();
    expect(screen.getByTestId("admin-billing-kyc-reviews-list")).toHaveTextContent("Asked for a newer form");
    expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument();
  });

test("a reader who may review but not hold is offered the review only", async () => {
  accounts[CASEY] = { ...casey, override_enabled: false };
  await openCasey();
  expect(screen.getByTestId(id("form"))).toBeInTheDocument();
  expect(screen.queryByTestId("admin-billing-kyc-hold")).not.toBeInTheDocument();
});

test("the form says what a review is, and its fields carry their names and the hint", async () => {
  await openCasey();
  expect(screen.getByTestId(id("means")).textContent).toBe("A review is a record only. It doesn't place or lift a hold, "
    + "change anything at Stripe, or notify anyone. Once recorded, it can't be edited or removed here.");
  expect(within(screen.getByLabelText("Outcome")).getAllByRole("option").map((o) => [o.value, o.textContent])).toEqual([
    ["", "Choose an outcome"], ["cleared", "Cleared"], ["needs_follow_up", "Needs follow-up"], ["escalate", "Escalate"]]);
  expect(screen.getByLabelText("Note (3 to 2,000 characters)")).toHaveAccessibleDescription("Don't include ID numbers or document details.");
});

test("a review is sent once with its outcome and trimmed note, and the list is read again", async () => {
  await openCasey();
  fill("needs_follow_up", "  Asked for a newer form ");
  api.post.mockImplementationOnce(() => { accounts[CASEY] = { ...casey, reviews: [filed] }; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(sent(0)).toEqual({ url: `${CASEY}/review`, body: { outcome: "needs_follow_up", note: "Asked for a newer form" },
    key: expect.stringMatching(/^payout-review-[A-Za-z0-9-]{6,100}$/) });
  expect(notice().textContent).toBe("Your review was recorded.");
  expect(screen.getByTestId("admin-billing-kyc-reviews-list")).toHaveTextContent("Asked for a newer form");
  expect([note().value, screen.getByTestId(id("outcome")).value]).toEqual(["", ""]);
  expect(reads(CASEY)).toBe(2);
});

test("a practice is reviewed at its own address", async () => {
  await openCasey();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  fill();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(0).url).toBe(`${SAM}/review`);
});

test.each([
  ["no outcome", "", "Fine", "Choose an outcome.", [true, false]],
  ["two characters and spaces", "cleared", "  ab  ", "Write a note of 3 to 2,000 characters. Yours has 2.", [false, true]],
  ["2,001 characters", "cleared", "a".repeat(2001), "Write a note of 3 to 2,000 characters. Yours has 2,001.", [false, true]],
  ["neither", "", "", "Choose an outcome. Write a note of 3 to 2,000 characters. Yours has 0.", [true, true]],
])("%s is refused in the form, at the field, and nothing is sent", async (_, outcome, text, words, [badOutcome, badNote]) => {
  await openCasey();
  fill(outcome, text);
  await send();
  expect(notice().textContent).toBe(words);
  expect(screen.getByTestId(id("outcome")).getAttribute("aria-invalid")).toBe(String(badOutcome));
  expect(note().getAttribute("aria-invalid")).toBe(String(badNote));
  expect(screen.getByTestId(id(badOutcome ? "outcome" : "note"))).toHaveFocus();
  expect(screen.getByTestId(id(badNote ? "note" : "outcome"))).toHaveAccessibleDescription(expect.stringContaining(words));
  expect(api.post).not.toHaveBeenCalled();
  fill("cleared", "Looked at it");
  expect(notice()).toBeEmptyDOMElement();
  expect(note()).toBeValid();
});

test.each([["3", "abc"], ["2,000", "a".repeat(2000)], ["2,000 as the server counts them", "🐴".repeat(2000)]])(
  "a note of %s characters is sent", async (_, text) => {
    await openCasey();
    fill("cleared", text);
    api.post.mockResolvedValueOnce({ data: { ok: true } });
    await send();
    expect(sent(0).body.note).toBe(text);
  });

test("the server's own refusal of the form is shown in full, and what was typed stays", async () => {
  await openCasey();
  fill();
  api.post.mockRejectedValueOnce({ response: { status: 422, headers: {}, data: { detail: [
    { loc: ["body", "outcome"], msg: "String should match pattern" }, { loc: ["body", "note"], msg: "String should have at most 2000 characters" }] } } });
  await send();
  expect(notice().textContent).toBe("Not recorded. String should match pattern. String should have at most 2000 characters.");
  expect(note()).toHaveValue("Looked at the account");
  expect(button()).toHaveTextContent("Record review");
});

test("the authenticator step keeps the key; a changed note gets a new one", async () => {
  await openCasey();
  fill();
  api.post.mockRejectedValue(stepUp);
  await send();
  expect(notice().textContent).toBe('Enter your authenticator code in the box that opened, then press "Record review" again. Nothing was recorded yet.');
  await userEvent.click(button());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(sent(1)).toEqual(sent(0));
  await waitFor(() => expect(button()).toHaveTextContent("Record review"));
  fill("cleared", "Looked at it again");
  await userEvent.click(button());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(sent(2).key).not.toBe(sent(0).key);
});

test.each([
  ["a lost answer", lost, "its answer was lost or is still being worked out"],
  ["a server error", coded(503, "admin_action_uncertain"), "its answer was lost or is still being worked out"],
  ["one still running", coded(409, "admin_action_in_progress"), "the server is still working it out"],
  ["one not settled", coded(409, "admin_action_unresolved"), "the server is still working it out"],
])("after %s the review is not confirmed, cannot be edited, and Check again sends the same key and body", async (_, error, why) => {
  await openCasey();
  fill();
  api.post.mockRejectedValueOnce(error);
  await send();
  expect(notice().textContent).toBe(`Your review is not confirmed yet: ${why}. Press "Check again" to confirm it.`);
  expect(button()).toHaveTextContent("Check again");
  expect(note()).toHaveAttribute("readonly");
  expect(screen.getByTestId(id("outcome"))).toBeDisabled();
  expect(screen.getByTestId(id("form"))).toHaveTextContent(
    "Stay on this page until the review is confirmed: if you leave, look at the list before you record it again.");
  expect(reads(CASEY)).toBe(2);
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(button());
  await waitFor(() => expect(notice().textContent).toBe("Your review was recorded."));
  expect(sent(1)).toEqual(sent(0));
});

test("a check that is refused does not say the earlier review was not recorded", async () => {
  await openCasey();
  fill();
  api.post.mockRejectedValueOnce(lost);
  await send();
  api.post.mockRejectedValueOnce({ response: { status: 403, headers: {}, data: { detail: "Not allowed" } } });
  await userEvent.click(button());
  await waitFor(() => expect(notice().textContent).toBe("This check was refused: Not allowed. Your review is not confirmed yet."));
  expect(button()).toHaveTextContent("Check again");
});

test("Start over drops the key, warns that the review may still be recorded, and keeps the keyboard in the panel", async () => {
  await openCasey();
  fill();
  api.post.mockRejectedValueOnce(lost);
  await send();
  await userEvent.click(screen.getByTestId(id("start-over")));
  expect(notice().textContent).toBe("You let go of a review that was not confirmed. It may still be recorded: look at the list before you record it again.");
  expect(screen.getByRole("heading", { name: "Reviews · Casey Vet" })).toHaveFocus();
  await waitFor(() => expect(reads(CASEY)).toBe(3));
  await screen.findByTestId("admin-billing-kyc-detail");
  expect(note()).toHaveValue("");
  fill();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(button());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(sent(1).key).not.toBe(sent(0).key);
});

test.each(["admin_action_target_changed", "admin_action_not_applied", "admin_action_mismatch"])(
  "%s ends the review: what was typed stays and the next one gets a new key", async (code) => {
    await openCasey();
    fill();
    api.post.mockRejectedValueOnce(coded(409, code));
    await send();
    expect(notice().textContent).toBe("Not recorded. Check the account and record your review again.");
    expect(note()).toHaveValue("Looked at the account");
    api.post.mockResolvedValueOnce({ data: { ok: true } });
    await userEvent.click(button());
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(sent(1).key).not.toBe(sent(0).key);
  });

test("a mismatch after a lost answer does not say the earlier review was not recorded", async () => {
  await openCasey();
  fill();
  api.post.mockRejectedValueOnce(lost);
  await send();
  api.post.mockRejectedValueOnce(coded(409, "admin_action_mismatch"));
  await userEvent.click(button());
  await waitFor(() => expect(notice().textContent).toBe(
    "Your earlier review can no longer be confirmed from here. It may have been recorded: look at the list before you record it again."));
});

test("two presses before the screen can redraw send once, and the button stays the keyboard's while it waits", async () => {
  await openCasey();
  fill();
  const answer = deferred();
  api.post.mockReturnValue(answer.promise);
  button().focus();
  act(() => { fireEvent.submit(screen.getByTestId(id("form"))); fireEvent.submit(screen.getByTestId(id("form"))); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(button()).toHaveAttribute("aria-disabled", "true");
  expect(button()).toHaveFocus();
  fireEvent.submit(screen.getByTestId(id("form")));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { answer.resolve({ data: { ok: true } }); });
  await waitFor(() => expect(notice().textContent).toBe("Your review was recorded."));
});

test("an unconfirmed review keeps its key while another account and another tab are open", async () => {
  await openCasey();
  fill();
  api.post.mockRejectedValueOnce(lost);
  await send();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  expect(note()).toHaveValue("");
  expect(notice()).toBeEmptyDOMElement();
  await userEvent.click(screen.getByTestId("admin-billing-tab-payments"));
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  expect(button()).toHaveTextContent("Check again");
  expect(notice()).toHaveTextContent("Your review is not confirmed yet");
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(button());
  await waitFor(() => expect(notice().textContent).toBe("Your review was recorded."));
  expect(sent(1)).toEqual(sent(0));
});

test("what was said about a finished review goes when the account is closed; a draft stays", async () => {
  await openCasey();
  fill();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  fill("escalate", "Half written");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet"));
  expect(notice()).toBeEmptyDOMElement();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  expect([note().value, screen.getByTestId(id("outcome")).value]).toEqual(["Half written", "escalate"]);
});

test("an unconfirmed review whose sender may no longer record them says so and names no missing button", async () => {
  await openCasey();
  fill();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = { ...casey, review_enabled: false }; return Promise.reject(lost); });
  await userEvent.click(button());
  expect((await screen.findByTestId(id("cannot"))).textContent).toBe(
    "You can no longer record reviews, so your last one can't be confirmed from here. Look for it in the list.");
  expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument();
  expect(notice()).toBeEmptyDOMElement();
});

test("when the account cannot be read after a lost answer, the list is not called empty and the review can still be checked", async () => {
  await openCasey();
  fill();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = Object.assign(new Error("x"), { response: { status: 503, data: { detail: "down" } } }); return Promise.reject(lost); });
  await userEvent.click(button());
  expect((await screen.findByText("The reviews could not be read."))).toBeInTheDocument();
  expect(screen.queryByTestId("admin-billing-kyc-reviews-none")).not.toBeInTheDocument();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(button());
  await waitFor(() => expect(sent(1)).toEqual(sent(0)));
});

test("a new review is not sent while the account is being read again", async () => {
  await openCasey();
  fill();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  const reading = deferred();
  const before = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === CASEY ? reading.promise : before(url)));
  await userEvent.click(button());
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-reviews-unread")).toHaveTextContent("Reading the reviews…"));
  fill("escalate", "Another one");
  expect(button()).toHaveAttribute("aria-disabled", "true");
  fireEvent.submit(screen.getByTestId(id("form")));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { reading.resolve({ data: casey }); });
  expect(note()).toHaveValue("Another one");
  expect(button()).not.toHaveAttribute("aria-disabled");
});

test.each([[403, "Billing access required."], [404, "Account not found."], [409, "Payout eligibility applies to providers and trainers."]])(
  "a %s refusal reads the account again, and its words stay when the form goes", async (status, words) => {
    await openCasey();
    fill();
    api.post.mockImplementationOnce(() => {
      accounts[CASEY] = { ...casey, review_enabled: false };
      return Promise.reject({ response: { status, headers: {}, data: { detail: words } } });
    });
    await send();
    await waitFor(() => expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument());
    expect(reads(CASEY)).toBe(2);
    expect(notice().textContent).toBe(`Not recorded. ${words}`);
  });

test("a form the server has withdrawn does not come back while the account is read again", async () => {
  await openCasey();
  fill();
  api.post.mockImplementationOnce(() => {
    accounts[CASEY] = { ...casey, review_enabled: false, resync_enabled: true };
    return Promise.reject({ response: { status: 403, headers: {}, data: { detail: "Billing access required." } } });
  });
  await send();
  await waitFor(() => expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument());
  const reading = deferred();
  const before = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === CASEY ? reading.promise : before(url)));
  api.post.mockResolvedValueOnce({ data: { changed: false, previous_status: "eligible", status: "eligible" } });
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await screen.findByTestId("admin-billing-kyc-reviews-unread");
  expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument();
  await act(async () => { reading.reject(lost); });
  expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument();
});

test("a hold answered beside it leaves an untouched review form, and the keyboard in it", async () => {
  accounts[CASEY] = { ...casey, override_enabled: true };
  await openCasey();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-hold-reason"), "Identity report");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-hold-review"));
  const answer = deferred();
  const reading = deferred();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-hold-send"));
  act(() => note().focus());
  const before = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === CASEY ? reading.promise : before(url)));
  await act(async () => { answer.resolve({ data: { ok: true } }); });
  expect(screen.getByTestId("admin-billing-kyc-reviews-unread")).toBeInTheDocument();
  expect(note()).toHaveFocus();
  await act(async () => { reading.resolve({ data: { ...casey, override_enabled: true } }); });
  expect(note()).toHaveFocus();
});
