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
const free = { id: "u1", full_name: "Casey Vet", status: "eligible", has_account: true, override_enabled: true, payouts: [], eligibility: {} };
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
  await waitFor(() => expect(screen.getByTestId(id("notice"))).not.toHaveTextContent("Reading the account"));
}
const notice = () => screen.getByTestId(id("notice"));

test.each([["false", { override_enabled: false }], ["absent", { override_enabled: undefined }]])(
  "nothing is offered when the server's flag is %s", async (_, flag) => {
    accounts[CASEY] = { ...free, ...flag };
    await openCasey();
    expect(screen.queryByTestId(id())).not.toBeInTheDocument();
  });

test("an account that has not started payment setup has nothing to hold", async () => {
  accounts[CASEY] = { ...free, status: "not_started", has_account: false };
  await openCasey();
  expect(screen.getByTestId(id("none"))).toHaveTextContent("nothing to hold yet");
  expect(screen.queryByTestId(id("form"))).not.toBeInTheDocument();
});

test("a payee who has an account but no eligibility yet also reads not_started, and can be held", async () => {
  accounts[CASEY] = { ...free, status: "not_started", eligibility: null };
  await openCasey();
  expect(screen.queryByTestId(id("none"))).not.toBeInTheDocument();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(sent(0).body.action).toBe("hold");
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet.");
});

test("a practice is held and lifted at its own address", async () => {
  await openCasey();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  await review();
  api.post.mockImplementationOnce(() => { accounts[SAM] = { ...heldNow, id: "p2", full_name: "Sam Practice" }; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Sam Practice.");
  await review("Cleared");
  api.post.mockImplementationOnce(() => { accounts[SAM] = sam; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect([sent(0), sent(1)].map((s) => [s.url, s.body.action])).toEqual([[`${SAM}/override`, "hold"], [`${SAM}/override`, "lift"]]);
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
  expect(screen.getByTestId(id("until"))).toBeInvalid();
  expect(screen.getByTestId(id("until"))).toHaveAccessibleDescription(/Choose an end date that is still to come/);
  expect(screen.queryByTestId(id("confirm"))).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId(id("until")), { target: { value: "2099-01-05T10:30" } });
  expect(screen.getByTestId(id("until"))).toBeValid();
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
  expect(notice()).toHaveTextContent("Whether a hold is in place is not known yet. The account showed no hold when it was last read");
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

// A refusal of the second attempt says nothing about the first, which may have been applied. Its reason is given.
const badEnd = { response: { status: 422, headers: {}, data: { detail: "expires_at must be in the future" } } };
const elsewhere = Object.assign(new Error("The session changed in another tab. Reload."), { notSent: true });
const noRole = { response: { status: 403, headers: {}, data: { detail: "billing authority required" } } };
test.each([
  ["a step-up", stepUp, "Your action is not confirmed yet. Enter your authenticator code in the box that opened."],
  ["an audit refusal", coded(503, "audit_unavailable"), "This check was refused: server words for audit_unavailable"],
  ["a 422", badEnd, "This check was refused: Check the reason and the end date, which must still be to come."],
  ["a 403", noRole, "This check was refused: billing authority required"],
  ["a request that was not sent", elsewhere, "This check was refused: The session changed in another tab. Reload."],
])("after a lost answer, %s on the next attempt does not make it a refusal", async (_, error, words) => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(error);
  await send();
  await send();
  expect(notice()).toHaveTextContent(words);
  expect(notice()).toHaveTextContent("not confirmed yet");
  expect(notice()).not.toHaveTextContent("Not applied");
  expect(screen.getByTestId(id("send"))).toHaveTextContent("Check again");
  expect(sent(1)).toEqual(sent(0));
});

// On a first attempt the same refusals mean nothing was applied: the key is kept and the account is not read again.
test.each([
  ["an audit refusal", coded(503, "audit_unavailable"), "Not applied. server words for audit_unavailable"],
  ["a 422", badEnd, "Not applied. Check the reason and the end date, which must still be to come."],
  ["a 403", noRole, "Not applied. billing authority required"],
  ["a request that was not sent", elsewhere, "Not applied. The session changed in another tab. Reload."],
])("%s on the first attempt is a refusal, in words that say what to do", async (_, error, words) => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(error);
  await send();
  expect(notice().textContent.trim()).toBe(words);
  expect(reads(CASEY)).toBe(1);
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed."));
  expect(sent(1)).toEqual(sent(0));
});

test("a mismatch ends the action; after a lost answer it does not say the earlier one was not applied", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(coded(409, "admin_action_mismatch"));
  await send();
  expect(notice()).toHaveTextContent("Not applied. Review the action and send it again. No hold is in place on Casey Vet.");
  await userEvent.click(screen.getByTestId(id("review")));
  api.post.mockRejectedValueOnce(lost).mockRejectedValueOnce(coded(409, "admin_action_mismatch"));
  await send();
  await send();
  expect(notice()).toHaveTextContent("Your earlier action can no longer be confirmed from here. It may have been applied. No hold is in place on Casey Vet.");
  expect(notice()).not.toHaveTextContent("Not applied");
  expect(sent(1).key).not.toBe(sent(0).key);
});

test("an unconfirmed action whose sender may no longer place holds says who can check it, and names no missing button", async () => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(lost).mockImplementationOnce(() => { accounts[CASEY] = { ...free, override_enabled: false }; return Promise.reject(noRole); });
  await send();
  await send();
  expect(screen.queryByTestId(id("send"))).not.toBeInTheDocument();
  expect(notice()).toHaveTextContent("your action may still be applied. You can no longer place or lift holds, so ask someone who can to check it.");
  expect(notice()).not.toHaveTextContent(/Check again|Start over/);
});

// ---------------------------------------------------------------------------
// What is said about the hold is the account as it is now

test("what was said about a finished hold goes when the account is closed, and reopening shows it as it is", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true } }); });
  await send();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  accounts[CASEY] = free;  // someone else lifted it, or it ended
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · eligible");
  expect(notice()).toBeEmptyDOMElement();
});

test("when the re-read fails and Try again works, the hold is said from that read", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = UNREADABLE; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(notice()).toHaveTextContent("Your hold was placed. Whether a hold is in place is not known yet: the account could not be read.");
  accounts[CASEY] = heldNow;
  await userEvent.click(screen.getByTestId("admin-billing-kyc-detail-retry"));
  await screen.findByTestId("admin-billing-kyc-detail");
  expect(notice().textContent.trim()).toBe("Your hold was placed. A hold is in place on Casey Vet.");
});

test("the answer is shown before the account has been read again, with no claim about the hold and no old copy beside it", async () => {
  const slow = deferred();
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = slow.promise; api.get.mockImplementationOnce(() => Promise.resolve({ data: roster })).mockImplementationOnce(() => slow.promise); return Promise.resolve({ data: { ok: true } }); });
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed. Reading the account to see whether a hold is in place."));
  expect(screen.queryByTestId("admin-billing-kyc-detail")).not.toBeInTheDocument();
  await act(async () => { slow.resolve({ data: heldNow }); await slow.promise; });
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet.");
});

test("an answer that arrives after the tab was left and reopened refreshes the account that is open now", async () => {
  const answer = deferred();
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  await userEvent.click(screen.getByTestId("admin-billing-tab-payments"));
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · eligible");
  const rosters = reads(ROSTER);
  accounts[CASEY] = heldNow;
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · admin_hold"));
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet.");
  expect(reads(ROSTER)).toBe(rosters + 1);
});

test.each(["refused", "answered"])("a resync still running when a hold is placed is not lost when it is %s", async (how) => {
  const resync = deferred();
  const other = "admin-billing-kyc-resync";
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await review();
  await userEvent.type(screen.getByTestId(`${other}-reason`), "Webhook lost");
  api.post.mockReturnValueOnce(resync.promise);
  await userEvent.click(screen.getByTestId(`${other}-submit`));
  api.post.mockImplementationOnce(() => { accounts[CASEY] = { ...heldNow, resync_enabled: true }; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(screen.getByTestId(`${other}-submit`)).toHaveTextContent("Reading…");  // the form came back still busy
  await act(async () => {
    if (how === "refused") resync.reject({ response: { status: 409, headers: {}, data: { detail: "This account changed while Stripe was being read." } } });
    else resync.resolve({ data: { changed: false, status: "eligible" } });
    await resync.promise.catch(() => {});
  });
  expect(await screen.findByTestId(`${other}-${how === "refused" ? "notice" : "result"}`)).toHaveTextContent(
    how === "refused" ? "This account changed while Stripe was being read." : "When Stripe was read, this account was eligible and nothing changed.");
  expect(await screen.findByTestId(`${other}-reason`)).toHaveValue(how === "refused" ? "Webhook lost" : "");
  expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Casey Vet.");
});

test("a resync result already showing goes when a hold is answered", async () => {
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  api.post.mockResolvedValueOnce({ data: { changed: true, previous_status: "pending_verification", status: "eligible" } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByTestId("admin-billing-kyc-resync-result")).toHaveTextContent("When Stripe was read, this account went from pending_verification to eligible.");
  await screen.findByTestId("admin-billing-kyc-detail");
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(screen.queryByTestId("admin-billing-kyc-resync-result")).not.toBeInTheDocument();
});

test("a resync still running when its account is closed and reopened cannot be started twice, and its answer is shown", async () => {
  const resync = deferred();
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  api.post.mockReturnValueOnce(resync.promise);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-resync-submit")).toBeDisabled();
  await act(async () => { resync.reject({ response: { status: 409, headers: {}, data: { detail: "This account changed." } } }); await resync.promise.catch(() => {}); });
  expect(screen.getByTestId("admin-billing-kyc-resync-notice")).toHaveTextContent("This account changed.");
  expect(screen.getByTestId("admin-billing-kyc-resync-submit")).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a hold whose end date has passed since the account was read is not called in place", async () => {
  const past = { ...heldNow, eligibility: { admin_hold: { ...heldNow.eligibility.admin_hold, expires_at: "2020-01-05T10:30:00+00:00" } } };
  accounts[CASEY] = past;
  await openCasey();
  expect(screen.getByTestId(id("current"))).toHaveTextContent(/A hold was in place, placed .* It was due to end .*2020.* Open the account again/);
  expect(screen.getByTestId(id())).not.toHaveTextContent("A hold is in place");
  await review("Cleared");
  api.post.mockRejectedValueOnce(coded(409, "admin_action_target_changed"));
  await send();
  expect(notice()).toHaveTextContent(/Not applied: this account changed .* The hold on Casey Vet was due to end .*2020/);
  expect(notice()).not.toHaveTextContent("A hold is in place");
});

test("a hold whose end date comes while the account is open stops being called in place", async () => {
  const later = window.setTimeout;
  const start = Date.now();
  let ring = null;  // the panel's own timer, rung by hand
  const timer = jest.spyOn(window, "setTimeout").mockImplementation((run, wait, ...rest) => {
    if (!(wait > 3000000)) return later(run, wait, ...rest);
    ring = run;
    return 0;
  });
  const clock = jest.spyOn(Date, "now");
  try {
    accounts[CASEY] = { ...heldNow, eligibility: { admin_hold: { ...heldNow.eligibility.admin_hold, expires_at: new Date(start + 3600000).toISOString() } } };
    await openCasey();
    expect(screen.getByTestId(id("current"))).toHaveTextContent("A hold is in place");
    expect(ring).not.toBeNull();
    clock.mockReturnValue(start + 3600001);
    act(() => ring());
    expect(screen.getByTestId(id("current"))).toHaveTextContent("A hold was in place");
  } finally {
    clock.mockRestore();
    timer.mockRestore();
  }
});

test("a resync still running when the tab is left cannot be started twice, and its refusal is shown", async () => {
  const resync = deferred();
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  api.post.mockReturnValueOnce(resync.promise);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await userEvent.click(screen.getByTestId("admin-billing-tab-payments"));
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-resync-submit")).toBeDisabled();
  await act(async () => { resync.reject({ response: { status: 409, headers: {}, data: { detail: "This account changed." } } }); await resync.promise.catch(() => {}); });
  expect(screen.getByTestId("admin-billing-kyc-resync-notice")).toHaveTextContent("This account changed.");
});

test("a resync answered while its account is closed is still reported after a hold sent beside it", async () => {
  const resync = deferred();
  const hold = deferred();
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await review();
  api.post.mockReturnValueOnce(resync.promise).mockReturnValueOnce(hold.promise);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await userEvent.click(screen.getByTestId(id("send")));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  accounts[CASEY] = { ...heldNow, resync_enabled: true };
  await act(async () => { resync.resolve({ data: { changed: false, status: "eligible" } }); await resync.promise; });
  await act(async () => { hold.resolve({ data: { ok: true } }); await hold.promise; });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-resync-result")).toHaveTextContent("When Stripe was read, this account was eligible and nothing changed.");
  expect(notice()).toHaveTextContent("Your hold was placed.");
});

test("the server's words about the end date do not follow the account to the lift form", async () => {
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce({ response: { status: 422, headers: {}, data: { detail: "expires_at must be in the future" } } });
  await userEvent.click(screen.getByTestId(id("send")));
  await waitFor(() => expect(notice()).toHaveTextContent("Check the reason and the end date"));
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { changed: false, status: "eligible" } }); });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByTestId(id("review"))).toHaveTextContent("Review lift");
  await waitFor(() => expect(notice()).toBeEmptyDOMElement());
});

test.each(["admin_action_unresolved", "admin_action_in_progress"])("%s is not called a lost answer", async (code) => {
  await openCasey();
  await review();
  api.post.mockRejectedValueOnce(coded(409, code));
  await send();
  expect(notice()).toHaveTextContent("the server is still working out this action or an earlier one on this account");
  expect(notice()).not.toHaveTextContent("lost");
});

test("a refusal in the server's own words stays when the account turns out to be held", async () => {
  await openCasey();
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.reject({ response: { status: 409, headers: {}, data: { detail: "Refused in other words." } } }); });
  await send();
  expect(screen.getByTestId(id("review"))).toHaveTextContent("Review lift");
  expect(notice()).toHaveTextContent("Not applied. Refused in other words. A hold is in place on Casey Vet.");
});

test("the end date's error does not follow the account to the lift form, which has no end date", async () => {
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  fireEvent.change(screen.getByTestId(id("until")), { target: { value: "2020-01-01T10:00" } });
  await review();
  expect(notice()).toHaveTextContent("Choose an end date");
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { changed: false, status: "eligible" } }); });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByTestId(id("review"))).toHaveTextContent("Review lift");
  await waitFor(() => expect(notice()).toBeEmptyDOMElement());
});

test("pressing the tab that is already open leaves the account open", async () => {
  await openCasey();
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet");
});

test("two accounts with actions under way each keep their own answer, key and address", async () => {
  const casey = deferred();
  const other = deferred();
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(casey.promise).mockReturnValueOnce(other.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));
  await review("Second report");
  await userEvent.click(screen.getByTestId(id("send")));
  accounts[SAM] = { ...heldNow, id: "p2", full_name: "Sam Practice" };
  await act(async () => { casey.reject(lost); other.resolve({ data: { ok: true } }); await casey.promise.catch(() => {}); });
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed. A hold is in place on Sam Practice."));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  expect(notice()).toHaveTextContent("Your action is not confirmed yet");
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(2)).toEqual(sent(0));
  expect(sent(1)).toMatchObject({ url: `${SAM}/override`, body: { action: "hold", reason: "Second report" } });
});

test("an older read of the account that fails after a newer one has started is not shown", async () => {
  const old = deferred();
  const answer = deferred();
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  api.get.mockImplementationOnce(() => old.promise);  // opening the account again starts this read
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  accounts[CASEY] = heldNow;
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · admin_hold");
  await act(async () => { old.reject(UNREADABLE); await old.promise.catch(() => {}); });
  expect(screen.queryByTestId("admin-billing-kyc-detail-error")).not.toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · admin_hold");
});

// ---------------------------------------------------------------------------
// The keyboard

test("a hold's answer does not take the keyboard from someone writing elsewhere on the page", async () => {
  const answer = deferred();
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Web");
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed."));
  expect(screen.getByRole("heading", { name: "Hold on new payments · Casey Vet" })).not.toHaveFocus();
  expect(await screen.findByTestId("admin-billing-kyc-resync-reason")).toHaveValue("Web");
});

test("a press on plain text while a hold is awaited keeps its answer from moving the keyboard", async () => {
  const answer = deferred();
  await openCasey();
  await review();
  api.post.mockReturnValueOnce(answer.promise);
  await userEvent.click(screen.getByTestId(id("send")));
  await userEvent.click(screen.getByRole("heading", { name: "Billing control center" }));
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  await waitFor(() => expect(notice()).toHaveTextContent("Your hold was placed."));
  expect(document.body).toHaveFocus();
});

test("a reason being typed for a hold is not cut off while the account is read again", async () => {
  const again = deferred();
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  const resync = deferred();
  api.post.mockReturnValueOnce(resync.promise);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await userEvent.type(screen.getByTestId(id("reason")), "Iden");
  const read = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === CASEY ? again.promise : read(url)));
  await act(async () => { resync.resolve({ data: { changed: false, status: "eligible" } }); await resync.promise; });
  expect(screen.queryByTestId("admin-billing-kyc-detail")).not.toBeInTheDocument();
  await userEvent.type(screen.getByTestId(id("reason")), "tity");
  expect(screen.getByTestId(id("reason"))).toHaveValue("Identity");
  expect(screen.getByTestId(id("review"))).toBeDisabled();
  fireEvent.submit(screen.getByTestId(id("form")));
  expect(screen.queryByTestId(id("confirm"))).not.toBeInTheDocument();
  await act(async () => { again.resolve({ data: free }); await again.promise; });
  expect(screen.getByTestId(id("review"))).toBeEnabled();
});

test("after a hold, Go back and Start over the keyboard is left on the panel", async () => {
  const title = () => screen.getByRole("heading", { name: "Hold on new payments · Casey Vet" });
  await openCasey();
  await review();
  await userEvent.click(screen.getByTestId(id("back")));
  expect(title()).toHaveFocus();
  await userEvent.click(screen.getByTestId(id("review")));
  api.post.mockRejectedValueOnce(lost);
  await send();
  await userEvent.click(screen.getByTestId(id("start-over")));
  await waitFor(() => expect(title()).toHaveFocus());
  await screen.findByTestId("admin-billing-kyc-detail");
  await review();
  api.post.mockImplementationOnce(() => { accounts[CASEY] = heldNow; return Promise.resolve({ data: { ok: true } }); });
  await send();
  expect(title()).toHaveFocus();
});

test("a confirmed hold is not sent while the account is being read again", async () => {
  const again = deferred();
  accounts[CASEY] = { ...free, resync_enabled: true };
  await openCasey();
  await review();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  const read = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === CASEY ? again.promise : read(url)));
  api.post.mockResolvedValueOnce({ data: { changed: false, status: "eligible" } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await waitFor(() => expect(screen.getByTestId(id("send"))).toHaveAttribute("aria-disabled", "true"));
  await userEvent.click(screen.getByTestId(id("send")));
  expect(api.post).toHaveBeenCalledTimes(1);  // the resync
  await act(async () => { again.resolve({ data: free }); await again.promise; });
  await waitFor(() => expect(screen.getByTestId(id("send"))).not.toHaveAttribute("aria-disabled"));
});

test("two presses before the screen can redraw send once", async () => {
  await openCasey();
  await review();
  api.post.mockReturnValue(new Promise(() => {}));
  const button = screen.getByTestId(id("send"));
  act(() => { button.click(); button.click(); });
  expect(api.post).toHaveBeenCalledTimes(1);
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
  expect(notice()).toBeEmptyDOMElement();  // it named a button that is not here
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
    accounts[CASEY] = { ...free, status: "not_started", has_account: false };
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
  expect(screen.getByTestId(id("send"))).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByTestId(id("send"))).toHaveFocus();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await screen.findByTestId("admin-billing-kyc-detail");
  accounts[CASEY] = heldNow;
  await act(async () => { answer.resolve({ data: { ok: true } }); await answer.promise; });
  await waitFor(() => expect(reads(ROSTER)).toBe(2));
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice · eligible");
  expect(notice()).toBeEmptyDOMElement();
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId(id("current"));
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
  expect(notice()).toHaveTextContent("You let go of an action that was not confirmed. It may still be applied. No hold is in place on Casey Vet.");
  await review();
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  await send();
  expect(sent(1).key).not.toBe(sent(0).key);
});
