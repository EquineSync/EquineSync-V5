// Placing and lifting a hold on one payee's new payments (KycPayoutHold), driven through the billing page: who is
// offered it, what is confirmed, which key and body are sent, and what is said when the answer is not plain.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
const free = { id: "u1", full_name: "Casey Vet", status: "eligible", override_enabled: true, payouts: [], eligibility: {} };
const heldNow = { ...free, status: "admin_hold", eligibility: { admin_hold: {
  active: true, reason: "Identity report", placed_at: "2026-12-10T15:00:00+00:00", expires_at: null } } };
const sam = { ...free, id: "p2", full_name: "Sam Practice" };
const UNREADABLE = Object.assign(new Error("x"), { response: { status: 503, data: { detail: "down" } } });

let accounts;
const coded = (status, code) => ({ response: { status, headers: {}, data: { detail: { code, message: `server words for ${code}` } } } });
const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Privileged session refused." } } };
const lost = new Error("Network Error");
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const id = (name) => `admin-billing-kyc-hold${name ? `-${name}` : ""}`;
const sent = (n) => { const [url, body, config] = api.post.mock.calls[n]; return { url, body, key: config.headers["Idempotency-Key"] }; };
const reads = (url) => api.get.mock.calls.filter(([u]) => u === url).length;

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
  accounts = { [CASEY]: free, [SAM]: sam };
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
async function review(reason = "Identity report") {
  await userEvent.type(screen.getByTestId(id("reason")), reason);
  await userEvent.click(screen.getByTestId(id("review")));
}
// Presses the button and waits until the answer, and the re-read that may follow it, are both in.
async function send() {
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(screen.getByTestId(id("notice"))).not.toBeEmptyDOMElement());
}
const notice = () => screen.getByTestId(id("notice"));

test.each([["false", { override_enabled: false }], ["absent", { override_enabled: undefined }]])(
  "nothing is offered when the server's flag is %s", async (_, flag) => {
    accounts[CASEY] = { ...free, ...flag };
    await openCasey();
    expect(screen.queryByTestId(id())).not.toBeInTheDocument();
  });

test("an account that has not started payment setup has nothing to hold", async () => {
  accounts[CASEY] = { ...free, status: "not_started" };
  await openCasey();
  expect(screen.getByTestId(id("none"))).toHaveTextContent("nothing to hold yet");
  expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument();
});

test("a hold needs a reason, says what it does, names the payee, and is sent only after the confirmation", async () => {
  await openCasey();
  expect(screen.getByTestId(id("means"))).toHaveTextContent(
    "A hold stops new payments to this payee. Money already collected still pays out. A payment page that is already open can still be paid.");
  await userEvent.type(screen.getByTestId(id("reason")), " ab ");
  expect(screen.getByTestId(id("review"))).toBeDisabled();
  await userEvent.clear(screen.getByTestId(id("reason")));
  await review("  Identity report ");
  expect(screen.getByRole("heading", { name: "Place a hold on Casey Vet?" })).toHaveFocus();
  expect(screen.getByTestId(id("confirm"))).toHaveTextContent("New payments to Casey Vet stop until someone lifts the hold.");
  expect(screen.getByTestId(id("confirm"))).toHaveTextContent("Reason: Identity report");
  expect(api.post).not.toHaveBeenCalled();

  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true, status: "admin_hold" } }); });
  await send();
  expect(sent(0).url).toBe(`${CASEY}/override`);
  expect(sent(0).body).toEqual({ action: "hold", reason: "Identity report" });
  expect(sent(0).key).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet.");
  expect(screen.getByTestId(id("current"))).toHaveTextContent("It has no end date. Reason: Identity report");
  expect(screen.getByTestId(id("review"))).toHaveTextContent("Review lift");
  expect(screen.getByTestId(id("reason"))).toHaveValue("");  // the hold's reason is not offered for the lift
  expect(reads(ROSTER)).toBe(2);
});

test("an end date is sent as the moment chosen, and one that has passed is refused before anything is sent", async () => {
  await openCasey();
  fireEvent.change(screen.getByTestId(id("until")), { target: { value: "2020-01-01T10:00" } });
  await review();
  expect(notice()).toHaveTextContent("Choose an end date that is still to come");
  expect(screen.queryByTestId(id("confirm"))).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId(id("until")), { target: { value: "2099-01-05T10:30" } });
  await userEvent.click(screen.getByTestId(id("review")));
  expect(screen.getByTestId(id("confirm"))).toHaveTextContent("stop until Jan 5, 2099, 10:30 AM");
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(0).body).toEqual({ action: "hold", reason: "Identity report", expires_at: new Date(2099, 0, 5, 10, 30).toISOString() });
});

test("a held account is offered the lift, which carries no end date", async () => {
  accounts[CASEY] = heldNow;
  await openCasey();
  expect(screen.queryByTestId(id("until"))).not.toBeInTheDocument();
  await review("Cleared");
  expect(screen.getByRole("heading", { name: "Lift the hold on Casey Vet?" })).toBeInTheDocument();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = free; return Promise.resolve({ data: { ok: true, status: "eligible" } }); });
  await send();
  expect(sent(0).body).toEqual({ action: "lift", reason: "Cleared" });
  expect(notice()).toHaveTextContent("Your lift was applied. No hold is in place on Casey Vet.");
});

test("an answer that nothing changed is not called a hold placed", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true, noop: true, status: "admin_hold" } }); });
  await send();
  expect(notice()).toHaveTextContent("Nothing changed: a hold was already in place. A hold is in place on Casey Vet.");
});

test("the authenticator step keeps the key, and nothing is said to have changed", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(stepUp);
  await send();
  expect(notice()).toHaveTextContent('Enter your authenticator code in the box that opened, then press "Place hold" again. Nothing has changed yet.');
  expect(reads(CASEY)).toBe(1);
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed."));
  expect(sent(1)).toEqual(sent(0));
});

test("going back and returning without a change keeps the key; a changed reason gets a new one", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValue(stepUp);
  await send();
  await userEvent.click(screen.getByTestId(id("back")));
  await userEvent.click(screen.getByTestId(id("review")));
  await send();
  expect(sent(1)).toEqual(sent(0));
  await userEvent.click(screen.getByTestId(id("back")));
  await review(" again");
  await send();
  expect(sent(2).body.reason).toBe("Identity report again");
  expect(sent(2).key).not.toBe(sent(0).key);
});

// Every answer after which the hold may or may not have been applied.
const OPEN = [
  ["no answer at all", lost],
  ["a 502 from in front of the server", { response: { status: 502, headers: {}, data: "Bad gateway" } }],
  ["a 408", { response: { status: 408, headers: {}, data: {} } }],
  ["admin_action_uncertain", coded(503, "admin_action_uncertain")],
  ["admin_action_store_unavailable", coded(503, "admin_action_store_unavailable")],
  ["admin_action_unresolved", coded(409, "admin_action_unresolved")],
  ["admin_action_in_progress", coded(409, "admin_action_in_progress")],
];
test.each(OPEN)("after %s the hold is not known yet, and Check again sends the same key and body", async (_, error) => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(error);
  await send();
  expect(notice()).toHaveTextContent("Your action is not confirmed yet");
  expect(notice()).toHaveTextContent("Whether a hold is in place is not known yet. The account showed no hold when it was read just now");
  expect(screen.getByTestId(id("send"))).toHaveTextContent("Check again");
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true } }); });
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet."));
  expect(sent(1)).toEqual(sent(0));
});

test("a lost answer whose hold is seen on the re-read says it is in place, and keeps asking for its own confirmation", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.reject(lost); });
  await send();
  expect(notice()).toHaveTextContent('A hold is in place on Casey Vet. Press "Check again" to confirm that your action is the one that did it.');
  // the account is held now, and the unconfirmed action is still the hold, not a lift
  expect(screen.getByRole("heading", { name: "Place a hold on Casey Vet?" })).toBeInTheDocument();
});

test("a lost lift whose hold still shows is not known yet", async () => {
  accounts[CASEY] = heldNow;
  await openCasey();
  await review("Cleared");
  api.post.mockRejectedValueOnce(lost);
  await send();
  expect(notice()).toHaveTextContent("not known yet. The account still showed a hold");
});

test("when the account cannot be read after a lost answer, that is said and the action can still be checked", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = UNREADABLE; return Promise.reject(lost); });
  await send();
  expect(notice()).toHaveTextContent("Whether a hold is in place is not known yet: the account could not be read.");
  expect(screen.getByTestId("admin-billing-kyc-detail-error")).toBeInTheDocument();
  expect(screen.getByTestId(id("send"))).toBeEnabled();
});

// A refusal of the second attempt says nothing about the first, which may have been applied.
test.each([
  ["a step-up", stepUp], ["an audit refusal", coded(503, "audit_unavailable")],
  ["a 422", { response: { status: 422, headers: {}, data: { detail: "expires_at must be in the future" } } }],
  ["a request that was not sent", Object.assign(new Error("x"), { notSent: true })],
])("after a lost answer, %s on the next attempt does not make it a refusal", async (_, error) => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(error);
  await send();
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(notice()).toHaveTextContent("Your action is not confirmed yet"));
  expect(notice()).not.toHaveTextContent("Not applied");
  expect(screen.getByTestId(id("send"))).toHaveTextContent("Check again");
  expect(sent(1)).toEqual(sent(0));
});

test.each([
  ["admin_action_target_changed", "Not applied: this account changed before your action could be saved."],
  ["admin_action_not_applied", "Not applied: a later action on this account was saved first."],
])("%s ends the action, says whether a hold is in place, and the next one gets a new key", async (code, words) => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(coded(409, code));
  await send();
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent(`${words} No hold is in place on Casey Vet.`));
  expect(screen.getByTestId(id("reason"))).toHaveValue("Identity report");
  await userEvent.click(screen.getByTestId(id("review")));
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(2).body).toEqual(sent(0).body);
  expect(sent(2).key).not.toBe(sent(0).key);
});

test("when another operator's hold won, typing a reason for the lift does not bring back the hold's confirmation", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(stepUp);
  await send();
  accounts[CASEY] = heldNow;
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId(id("current"));
  await userEvent.type(screen.getByTestId(id("reason")), "Cleared");
  expect(screen.queryByTestId(id("confirm"))).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId(id("review")));
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(1).body).toEqual({ action: "lift", reason: "Cleared" });
  expect(sent(1).key).not.toBe(sent(0).key);
});

test("a 409 in the server's own words is shown with whether a hold is in place", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => {
    accounts[CASEY] = { ...free, status: "not_started" };
    return Promise.reject({ response: { status: 409, headers: {}, data: { detail: "This account has not started Connect onboarding; there is nothing to hold." } } });
  });
  await send();
  expect(notice()).toHaveTextContent("Not applied. This account has not started Connect onboarding; there is nothing to hold. No hold is in place on Casey Vet.");
  expect(screen.getByTestId(id("none"))).toBeInTheDocument();
});

test("an unconfirmed action keeps its key while another account and another tab are open", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(lost);
  await send();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice");
  expect(screen.getByTestId(id("form"))).toBeInTheDocument();
  expect(notice()).toBeEmptyDOMElement();
  await userEvent.click(screen.getByTestId("admin-billing-tab-payments"));
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed."));
  expect(sent(1)).toEqual(sent(0));
});

test("an answer that arrives while another account is open is kept for its own account and leaves the open one alone", async () => {
  const answer = deferred();
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  expect(screen.getByTestId(id("send"))).toBeDisabled();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await screen.findByTestId("admin-billing-kyc-detail");
  accounts[CASEY] = heldNow;
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  await waitFor(() => expect(reads(CASEY)).toBe(2));
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice · eligible");
  expect(notice()).toBeEmptyDOMElement();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet.");
});

test("an older read of the account that answers after the hold's re-read does not undo it", async () => {
  const old = deferred();
  const answer = deferred();
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  accounts[CASEY] = old.promise;
  api.get.mockImplementationOnce(() => old.promise);  // closing and opening the account starts this read
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  accounts[CASEY] = heldNow;
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · admin_hold");
  await act(async () => { old.resolve({ data: free }); await old.promise; });
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · admin_hold");
});

test("Start over lets go of an unconfirmed action, reads the account again and gives the next one a new key", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(lost);
  await send();
  const before = reads(CASEY);
  await userEvent.click(screen.getByTestId(id("start-over")));
  expect(await screen.findByTestId(id("reason"))).toHaveValue("");
  expect(reads(CASEY)).toBe(before + 1);
  await review();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(1).key).not.toBe(sent(0).key);
});
