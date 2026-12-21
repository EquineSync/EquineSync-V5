// FD-2026-09-19-01: the KYC & Payouts tab shows each account's payout
// summary, flags a failed first payout, and lists one account's payouts.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));

import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";

const roster = { items: [
  { kind: "individual", id: "u1", full_name: "Casey Vet", email: "casey@example.test", role: "veterinarian", status: "eligible",
    payouts: { count: 2, counts_by_status: { failed: 1, paid: 1 }, first_payout_failed: true, any_failed: true,
      first: { id: "po_1", status: "failed", amount_cents: 2463, currency: "usd", arrival_date: "2026-09-22T00:00:00+00:00" },
      last: { id: "po_2", status: "paid", amount_cents: 1000, currency: "usd" } } },
  { kind: "individual", id: "u2", full_name: "Sam Shoes", role: "farrier", status: "not_started",
    payouts: { count: 0, counts_by_status: {}, first: null, last: null, first_payout_failed: false, any_failed: false } },
] };
const detail = { id: "u1", full_name: "Casey Vet", status: "eligible",
  payout_summary: { first_payout_failed: true },
  payouts: [
    { id: "po_2", status: "paid", amount_cents: 1000, currency: "usd", arrival_date: "2026-09-24T00:00:00+00:00", automatic: true, destination_label: "bank_account ****6789" },
    { id: "po_1", status: "failed", amount_cents: 2463, currency: "usd", failure_code: "account_closed", failure_message: "The bank account has been closed." },
  ] };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: detail });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
});

test("the roster shows payout summaries and flags the failed first payout", async () => {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  const row = await screen.findByTestId("admin-billing-kyc-row-u1");
  expect(row).toHaveAttribute("data-first-payout-failed", "true");
  expect(row).toHaveTextContent("failed · 24.63 USD · 2026-09-22");
  expect(screen.getByTestId("admin-billing-kyc-row-u2")).toHaveTextContent("none yet");
  expect(screen.getByTestId("admin-billing-kyc-status-u1")).toHaveTextContent("eligible");
});

test("opening an account lists its payouts with failure reasons and no bank detail beyond the label", async () => {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-tripwire")).toHaveTextContent("first payout failed");
  expect(screen.getByTestId("admin-billing-payout-po_1")).toHaveTextContent("account_closed · The bank account has been closed.");
  expect(screen.getByTestId("admin-billing-payout-po_2")).toHaveTextContent("bank_account ****6789");
  expect(api.get).toHaveBeenCalledWith("/admin/billing/kyc/accounts/individual/u1");
});

// FF-33-R004: reading an account again from Stripe, only while the switch is on.
async function openAccount(withDetail) {
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: withDetail });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
}

test("the read-again form is not offered while the switch is off", async () => {
  await openAccount({ ...detail, resync_enabled: false });
  expect(screen.queryByTestId("admin-billing-kyc-resync")).not.toBeInTheDocument();
});

test("reading an account again sends the reason, says what changed and reloads the account", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  api.post.mockResolvedValueOnce({ data: { changed: true, previous_status: "pending_verification", status: "eligible" } });
  const submit = screen.getByTestId("admin-billing-kyc-resync-submit");
  expect(submit).toBeDisabled();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  const loads = api.get.mock.calls.filter(([url]) => url === "/admin/billing/kyc/accounts/individual/u1").length;
  await userEvent.click(submit);
  expect(api.post).toHaveBeenCalledWith("/admin/billing/kyc/accounts/individual/u1/resync", { reason: "Webhook lost" },
    { headers: { "Idempotency-Key": expect.stringMatching(/^kyc-resync-/) } });
  expect((await screen.findByTestId("admin-billing-kyc-resync-result")).textContent).toBe("When Stripe was read, this account went from pending_verification to eligible.");
  await screen.findByTestId("admin-billing-kyc-detail");
  expect(api.get.mock.calls.filter(([url]) => url === "/admin/billing/kyc/accounts/individual/u1").length).toBe(loads + 1);
});

test("a step-up request or Stripe's refusal is said plainly and nothing is claimed", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  api.post.mockRejectedValueOnce({ response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Privileged session refused." } } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByTestId("admin-billing-kyc-resync-notice")).toHaveTextContent("Nothing was read yet");
  api.post.mockRejectedValueOnce({ response: { status: 502, data: { detail: "Stripe could not be read; nothing was changed. Try again." } } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByText("Stripe could not be read; nothing was changed. Try again.")).toBeInTheDocument();
});

// The runner's own sentences (backend/core/admin_action_claims.py), as the server sends them.
const RUNNER = {
  in_progress: [409, { code: "admin_action_in_progress", message: "Another attempt may be applying this action. Repeat it with the same Idempotency-Key in a moment; it will not be applied twice." }],
  unresolved: [409, { code: "admin_action_unresolved", message: "This action may already have run and its result could not be confirmed, so it is not run again automatically. Check the current state; to run it again, send a new Idempotency-Key." }],
  stopped: [503, { code: "admin_action_uncertain", audit_outcome: "uncertain", message: "This action started and its result could not be confirmed, so some of it may have been applied. Repeat it with the same Idempotency-Key: it is not run again, and it answers with the result if that was saved. If it was not, check the current state and send a new key to run it again." }],
  done: [503, { code: "admin_action_uncertain", audit_outcome: "success", audit_outcome_recorded: true, message: "The account's status was refreshed from Stripe. Only its closing record couldn't be saved. It is done: don't run it again." }],
  store: [503, { code: "admin_action_store_unavailable", message: "The action record could not be read or saved, so this request applied nothing. An earlier attempt may have been applied: repeat it with the same Idempotency-Key, not a new one." }],
  not_applied: [409, { code: "admin_action_not_applied", message: "Not applied. A later action on this record was saved first. Review the current record; to apply this one, send a new key." }],
  mismatch: [409, { code: "admin_action_mismatch", message: "This Idempotency-Key belongs to a different request. Use a new key." }],
  changed: [409, { code: "admin_action_target_changed", message: "This account changed while Stripe was being read (a Stripe update, or a hold, lift or review); nothing was changed. Open it again to see the latest." }],
  key_required: [428, { code: "admin_action_key_required", message: "Send this action with an Idempotency-Key header that names it; repeat the same key to confirm it after a lost answer. Nothing was applied." }],
  key_invalid: [422, { code: "admin_action_key_invalid", message: "Idempotency-Key must be 6 to 128 letters, digits, '-' or '_'." }],
};
const runnerRefusal = (name) => ({ response: { status: RUNNER[name][0], data: { detail: RUNNER[name][1] } } });
const SAID = {
  in_progress: "This account may still be being read again. Press Read again in a moment: it won't run twice.",
  unresolved: "This account may already have been read again, and the result couldn't be confirmed. Check its status. To read it again, press Read again.",
  stopped: "This account may have been read again, and the result couldn't be confirmed. Check its status, then press Read again to confirm it: it won't run twice.",
  done: RUNNER.done[1].message,
  store: "The record of this action couldn't be read or saved, so this try changed nothing. Wait a minute, then press Read again.",
  not_applied: "Nothing was changed. To read the account from Stripe, press Read again.",
  mismatch: "Nothing was changed. To read the account from Stripe, press Read again.",
  changed: RUNNER.changed[1].message,
  key_required: "Nothing was changed. To read the account from Stripe, press Read again.",
  key_invalid: "Nothing was changed. To read the account from Stripe, press Read again.",
};
const accountReads = () => api.get.mock.calls.filter(([url]) => url === "/admin/billing/kyc/accounts/individual/u1").length;
const readAgain = async (error) => {
  api.post.mockReset();
  api.post.mockRejectedValueOnce(error);
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
};

// The person has a button, not a key: no answer of the runner tells them what to do with one. After an answer that may
// have changed the account, the account is read again.
test.each(Object.keys(RUNNER))("the runner's answer %s is said in terms of the button", async (name) => {
  await openAccount({ ...detail, resync_enabled: true });
  const reads = accountReads();
  await readAgain(runnerRefusal(name));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-resync-notice").textContent).toBe(SAID[name]));
  expect(screen.getByTestId("admin-billing-kyc-resync-notice").textContent).not.toMatch(/idempotency|\bkey\b/i);
  await screen.findByTestId("admin-billing-kyc-detail");
  expect(accountReads()).toBe(reads + (["unresolved", "stopped", "done"].includes(name) ? 1 : 0));
});

test("a resync that is done keeps its sentence while the account is read again, and when that read fails", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  api.get.mockImplementation((url) => (url === "/admin/billing/kyc/accounts" ? Promise.resolve({ data: roster }) : refused()));
  await readAgain(runnerRefusal("done"));
  expect(await screen.findByTestId("admin-billing-kyc-detail-error")).toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-resync-notice").textContent).toBe(SAID.done);
});

test("an unconfirmed try says who can check it once the form is no longer offered", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/admin/billing/kyc/accounts" ? roster : { ...detail, resync_enabled: false } }));
  await readAgain(runnerRefusal("stopped"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-resync-notice").textContent)
    .toBe(`${SAID.stopped} You can't read accounts again from here now, so ask someone who can to check this one.`));
  expect(screen.queryByTestId("admin-billing-kyc-resync")).not.toBeInTheDocument();
});

// Decision 3 (17 Dec 2026): the server runs one resync once per key, so a retry sends the same key and the same reason
// until the server answers for it: with a result, or with a 409 other than "still running". A 403 or a 429 keeps the
// key; a new reason starts a new resync. So does the next press after such a 409.
test("a retry after the record could not be saved sends the same key, and a refusal or a new reason a new one", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  const keyOf = (n) => api.post.mock.calls[n][2].headers["Idempotency-Key"];
  const blocked = "The account's status wasn't refreshed from Stripe, because we couldn't record the action. Nothing was changed. Wait a minute and try once more. If it is refused again, stop: the audit notice at the top of the Admin Portal shows recent audit failures.";
  api.post.mockReset();
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: "audit_unavailable", message: blocked } } } });
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByTestId("admin-billing-kyc-resync-notice")).toHaveTextContent(blocked);
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "admin_action_target_changed",
    message: "This account changed while Stripe was being read (a Stripe update, or a hold, lift or review); nothing was changed. Open it again to see the latest." } } } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(await screen.findByText(/a hold, lift or review\); nothing was changed\. Open it again/)).toBeInTheDocument();
  expect(keyOf(1)).toBe(keyOf(0));
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: "audit_unavailable", message: blocked } } } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(keyOf(2)).not.toBe(keyOf(1));
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), " again");
  api.post.mockResolvedValueOnce({ data: { changed: false, previous_status: "eligible", status: "eligible",
    notice: "The account's status was refreshed from Stripe. Only its closing record couldn't be saved. It is done: don't run it again." } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  expect(keyOf(3)).not.toBe(keyOf(2));
  expect(api.post.mock.calls[3][1]).toEqual({ reason: "Webhook lost again" });
  expect((await screen.findByTestId("admin-billing-kyc-resync-result")).textContent).toBe(
    "When Stripe was read, this account's status stayed eligible. The account's status was refreshed from Stripe. Only its closing record couldn't be saved. It is done: don't run it again.");
});

test("a lost answer is not said to have changed nothing, and its retry sends the same key", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  api.post.mockReset();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  const notice = await screen.findByTestId("admin-billing-kyc-resync-notice");
  expect(notice.textContent).toBe("The answer didn't arrive, so it isn't known yet whether the account was read again. "
    + "Press Read again: it won't run twice.");
  api.post.mockResolvedValueOnce({ data: { changed: false, previous_status: "eligible", status: "eligible" } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][2].headers["Idempotency-Key"]).toBe(api.post.mock.calls[0][2].headers["Idempotency-Key"]);
});

test("after a lost answer, a refusal before the resync keeps the key and says the earlier try is not confirmed", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  const keyOf = (n) => api.post.mock.calls[n][2].headers["Idempotency-Key"];
  const press = async (error, words) => {
    api.post.mockRejectedValueOnce(error);
    await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
    await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-resync-notice").textContent).toBe(words));
  };
  const refused = (status, detailBody) => ({ response: { status, data: { detail: detailBody } } });
  const earlier = "Your earlier try is not confirmed yet: press Read again, and it won't run twice.";
  const stepUp = { response: { status: 403, headers: { "x-privileged-session": "step_up_required" }, data: { detail: "Privileged session refused." } } };
  const code = "Enter your authenticator code in the box that opened, then press Read again.";
  api.post.mockReset();
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await press(stepUp, `${code} Nothing was read yet.`);
  await press(new Error("Network Error"), "The answer didn't arrive, so it isn't known yet whether the account was read again. "
    + "Press Read again: it won't run twice.");
  await press(stepUp, `${code} ${earlier}`);
  await press(refused(429, "Too many requests."), `Too many requests. ${earlier}`);
  await press(Object.assign(new Error("The signed-in session changed in another tab."), { notSent: true }),
    `The signed-in session changed in another tab. ${earlier}`);
  await press(runnerRefusal("store"), `${SAID.store} ${earlier}`);
  await press(runnerRefusal("in_progress"), SAID.in_progress);
  await press(runnerRefusal("unresolved"), SAID.unresolved);
  await screen.findByTestId("admin-billing-kyc-resync-submit");  // the account was read again
  expect([1, 2, 3, 4, 5, 6, 7].map(keyOf)).toEqual(Array(7).fill(keyOf(0)));
  await press(stepUp, `${code} Nothing was read yet.`);  // the server answered for that key: this is a new resync
  expect(keyOf(8)).not.toBe(keyOf(0));
});

test("a lost try keeps its reason and its key when the account is left and opened again", async () => {
  await openAccount({ ...detail, resync_enabled: true });
  api.post.mockReset();
  api.post.mockRejectedValueOnce({ response: { status: 408, data: {} } });
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "Webhook lost");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await screen.findByText(/isn't known yet/);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  const reason = await screen.findByTestId("admin-billing-kyc-resync-reason");
  await userEvent.type(reason, " again");
  expect(reason).toHaveValue("Webhook lost");  // another reason would be another resync
  expect(screen.getByText(/isn't known yet/)).toBeInTheDocument();
  api.post.mockRejectedValueOnce({ response: { status: 502, data: { detail: "Stripe could not be read; nothing was changed. Try again." } } });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-resync-notice").textContent)
    .toBe("Stripe could not be read; nothing was changed. Try again."));  // answered: the earlier try changed nothing
  expect(api.post.mock.calls[1][2].headers["Idempotency-Key"]).toBe(api.post.mock.calls[0][2].headers["Idempotency-Key"]);
  await userEvent.type(reason, " again");
  expect(reason).toHaveValue("Webhook lost again");
});

test("opening another account starts the read-again form afresh", async () => {
  const other = { id: "u2", full_name: "Sam Shoes", status: "not_started", payout_summary: {}, payouts: [], resync_enabled: true };
  await openAccount({ ...detail, resync_enabled: true });
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: { ...detail, resync_enabled: true } });
    if (url === "/admin/billing/kyc/accounts/individual/u2") return Promise.resolve({ data: other });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  await userEvent.type(screen.getByTestId("admin-billing-kyc-resync-reason"), "For Casey");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u2"));
  expect(await screen.findByText(/Sam Shoes · not_started/)).toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-resync-reason")).toHaveValue("");
});

// L5: the tab can be read again after a failure, and one account's failed read leaves the roster in place.
const refused = () => Promise.reject(Object.assign(new Error("Request failed with status code 503"), {
  response: { status: 503, data: { detail: { code: "audit_unavailable", message: "The audit store did not confirm this action's record, so it was not performed." } } },
}));
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };

test("a roster that failed to load is read again from the tab's Try again", async () => {
  let fail = true;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return fail ? refused() : Promise.resolve({ data: roster });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  expect(await screen.findByTestId("admin-billing-kyc-error")).toHaveTextContent("Not shown.");
  fail = false;
  await userEvent.click(screen.getByTestId("admin-billing-kyc-retry"));
  expect(await screen.findByTestId("admin-billing-kyc-row-u1")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-billing-kyc-error")).not.toBeInTheDocument();
});

test("one account's failed read says so beside the roster, which stays, and its Try again reads that account", async () => {
  let fail = true;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") return fail ? refused() : Promise.resolve({ data: detail });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-detail-error")).toHaveTextContent("Not shown.");
  expect(screen.getByTestId("admin-billing-kyc-table")).toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-row-u2")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-billing-kyc-error")).not.toBeInTheDocument();
  const rosterReads = api.get.mock.calls.filter(([u]) => u === "/admin/billing/kyc/accounts").length;
  fail = false;
  await userEvent.click(screen.getByTestId("admin-billing-kyc-detail-retry"));
  expect(await screen.findByTestId("admin-billing-kyc-tripwire")).toHaveTextContent("first payout failed");
  expect(screen.queryByTestId("admin-billing-kyc-detail-error")).not.toBeInTheDocument();
  // the account's Try again reads the account, not the roster
  expect(api.get.mock.calls.filter(([u]) => u === "/admin/billing/kyc/accounts").length).toBe(rosterReads);
});

test("an account's failure that arrives after another account was opened is not shown against it", async () => {
  const late = deferred();
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") return late.promise;
    if (url === "/admin/billing/kyc/accounts/individual/u2") return Promise.resolve({ data: { id: "u2", full_name: "Sam Shoes", status: "not_started", payouts: [] } });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u2"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Shoes");
  // the rejection and React's render of it both settle inside act, so absence below is measured after it
  await act(async () => {
    late.reject(Object.assign(new Error("x"), { response: { status: 503, data: { detail: { code: "audit_unavailable" } } } }));
    await late.promise.catch(() => {});
  });
  expect(screen.queryByTestId("admin-billing-kyc-detail-error")).not.toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Shoes");
});

const resyncable = { ...detail, status: "pending_verification", resync_enabled: true };
async function resyncOnce(reason) {
  await userEvent.type(await screen.findByTestId("admin-billing-kyc-resync-reason"), reason);
  await userEvent.click(screen.getByTestId("admin-billing-kyc-resync-submit"));
}

test("a held account whose status stayed the same is told only that, not that nothing changed", async () => {
  await openAccount({ ...detail, status: "admin_hold", resync_enabled: true });
  api.post.mockResolvedValueOnce({ data: { changed: false, previous_status: "admin_hold", status: "admin_hold" } });
  await resyncOnce("Webhook lost");
  expect((await screen.findByTestId("admin-billing-kyc-resync-result")).textContent).toBe("When Stripe was read, this account's status stayed admin_hold.");
});

test("when the account's re-read after a resync fails, the result stays, the old account goes, and Try again reads it", async () => {
  let accountReads = 0;
  let fail = false;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") {
      accountReads += 1;
      return fail ? refused() : Promise.resolve({ data: accountReads === 1 ? resyncable : { ...resyncable, status: "eligible" } });
    }
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · pending_verification");
  fail = true;
  api.post.mockResolvedValueOnce({ data: { changed: true, previous_status: "pending_verification", status: "eligible" } });
  await resyncOnce("Webhook lost");
  expect(await screen.findByTestId("admin-billing-kyc-detail-error")).toHaveTextContent("Not shown.");
  expect(screen.getByTestId("admin-billing-kyc-resync-result")).toHaveTextContent("When Stripe was read, this account went from pending_verification to eligible.");
  expect(screen.queryByTestId("admin-billing-kyc-detail")).not.toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-detail-failed")).toHaveTextContent("Casey Vet");
  fail = false;
  await userEvent.click(screen.getByTestId("admin-billing-kyc-detail-retry"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Casey Vet · eligible");
  expect(screen.queryByTestId("admin-billing-kyc-detail-error")).not.toBeInTheDocument();
});

test("a roster reload that fails after a resync keeps the roster and the open account, and its Try again reads the roster", async () => {
  let rosterReads = 0;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") { rosterReads += 1; return rosterReads === 2 ? refused() : Promise.resolve({ data: roster }); }
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: resyncable });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  api.post.mockResolvedValueOnce({ data: { changed: true, previous_status: "pending_verification", status: "eligible" } });
  await resyncOnce("Webhook lost");
  expect(await screen.findByTestId("admin-billing-kyc-error")).toHaveTextContent("Not shown.");
  expect(screen.getByTestId("admin-billing-kyc-table")).toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-resync-result")).toHaveTextContent("When Stripe was read, this account went from pending_verification to eligible.");
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toBeInTheDocument();
  const accountReads = api.get.mock.calls.filter(([u]) => u === "/admin/billing/kyc/accounts/individual/u1").length;
  await userEvent.click(screen.getByTestId("admin-billing-kyc-retry"));
  // after the third read has answered (a failed one would put the line back), the line is gone
  await waitFor(() => expect(rosterReads).toBe(3));
  await act(async () => {});
  expect(screen.queryByTestId("admin-billing-kyc-error")).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([u]) => u === "/admin/billing/kyc/accounts/individual/u1").length).toBe(accountReads);
});

test("a roster failure that arrives after a newer roster read answered is not shown", async () => {
  const late = deferred();
  let rosterReads = 0;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") { rosterReads += 1; return rosterReads === 2 ? late.promise : Promise.resolve({ data: roster }); }
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: resyncable });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  api.post.mockResolvedValue({ data: { changed: false, status: "pending_verification" } });
  await resyncOnce("First");   // roster read 2: still out
  await resyncOnce("Second");  // roster read 3: answers
  await screen.findByTestId("admin-billing-kyc-resync-result");
  expect(rosterReads).toBe(3);
  await act(async () => {
    late.reject(Object.assign(new Error("x"), { response: { status: 503, data: { detail: { code: "audit_unavailable" } } } }));
    await late.promise.catch(() => {});
  });
  expect(screen.queryByTestId("admin-billing-kyc-error")).not.toBeInTheDocument();
});

test("a roster reload that answers after a failed one clears the failure without Try again", async () => {
  let rosterReads = 0;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") { rosterReads += 1; return rosterReads === 2 ? refused() : Promise.resolve({ data: roster }); }
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: resyncable });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  api.post.mockResolvedValue({ data: { changed: false, status: "pending_verification" } });
  await resyncOnce("First");
  expect(await screen.findByTestId("admin-billing-kyc-error")).toBeInTheDocument();
  await resyncOnce("Second");
  // the failure is on screen before this, so waiting for it to go fails if it never does
  await waitFor(() => expect(screen.queryByTestId("admin-billing-kyc-error")).not.toBeInTheDocument());
  expect(rosterReads).toBe(3);
});

test("a resync answer that arrives after another account was opened is not shown against it", async () => {
  const answer = deferred();
  const other = { id: "u2", full_name: "Sam Shoes", status: "not_started", payout_summary: {}, payouts: [], resync_enabled: true };
  let rosterReads = 0;
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") { rosterReads += 1; return Promise.resolve({ data: roster }); }
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: resyncable });
    if (url === "/admin/billing/kyc/accounts/individual/u2") return Promise.resolve({ data: other });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  api.post.mockReturnValueOnce(answer.promise);
  await resyncOnce("Webhook lost");
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u2"));
  expect(await screen.findByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Shoes · not_started");
  const u2Reads = api.get.mock.calls.filter(([u]) => u === "/admin/billing/kyc/accounts/individual/u2").length;
  await act(async () => {
    answer.resolve({ data: { changed: true, previous_status: "pending_verification", status: "eligible" } });
    await answer.promise;
  });
  await waitFor(() => expect(rosterReads).toBe(2));   // the roster is read again: u1's status changed
  expect(screen.queryByTestId("admin-billing-kyc-resync-result")).not.toBeInTheDocument();
  expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Shoes · not_started");
  expect(api.get.mock.calls.filter(([u]) => u === "/admin/billing/kyc/accounts/individual/u2").length).toBe(u2Reads);
});
