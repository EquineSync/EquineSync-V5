// Place or lift a hold on one payee's new payments, from the billing page's KYC tab.
//
// The server applies one action once per Idempotency-Key (backend/core/admin_action_claims.py). So one key is made
// when the operator reviews an action, before anything is sent, and the same key and body are sent again after a lost
// answer, a refusal or the authenticator step. It goes when the action is settled or the operator changes it.
//
// What is kept per account (the reason, the end date, the key and what is known so far) belongs to the page, not to
// this panel: the account is re-read after an answer, and closing it or opening another must not lose a key whose
// action is still unconfirmed. Leaving the page does lose it. A new action is then safe to send: the server settles
// the earlier one first, or answers that the hold is already as asked.
import React, { useEffect, useRef } from "react";
import { api, parseDate } from "../../lib/api";
import { adminErrorText } from "../../lib/adminErrorText";
import { privilegedSessionCode } from "../../lib/privilegedSession";

const HELD = "admin_hold";
const NOT_STARTED = "not_started";
const REASON_MIN = 3;

const EMPTY = { verb: null, reason: "", until: "", step: "edit", key: null, body: null, busy: false, unknown: false, notice: null };

// The action is over and nothing of it was applied: its key is dropped.
const SETTLED_WORDS = {
  admin_action_target_changed: "Not applied: this account changed before your action could be saved.",
  admin_action_not_applied: "Not applied: a later action on this account was saved first.",
  admin_action_mismatch: "Not applied. Review the action and send it again.",
};
// Refusals with a 4xx status that still leave the action open.
const OPEN_CODES = new Set(["admin_action_in_progress", "admin_action_unresolved"]);

// "settled": over, not applied. "refused": this attempt applied nothing. "unknown": it may have been applied.
// Once an attempt may have been applied, a later attempt's refusal says nothing about that one, so only a settled
// answer (or a success) ends it.
export function outcomeOf(error, wasUnknown) {
  const status = error?.response?.status;
  const code = error?.response?.data?.detail?.code;
  if (Object.prototype.hasOwnProperty.call(SETTLED_WORDS, code)) return "settled";
  if (wasUnknown) return "unknown";
  if (error?.notSent || code === "audit_unavailable") return "refused";
  if (status >= 400 && status < 500 && status !== 408 && !OPEN_CODES.has(code)) return "refused";
  return "unknown";
}

const whenText = (iso) => parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });

function refusedText(error, again) {
  if (privilegedSessionCode(error) === "step_up_required") {
    return `Enter your authenticator code in the box that opened, then press "${again}" again. Nothing has changed yet.`;
  }
  if (error?.response?.status === 422) {
    return "Not applied. Check the reason and the end date, which must still be to come.";
  }
  return `Not applied. ${adminErrorText(error, "The request was refused. Try again.")}`;
}

// What the account's own re-read says about the hold. `fresh` is null when it could not be read.
export function standingText({ verb, name, fresh, unknown }) {
  if (!fresh) return "Whether a hold is in place is not known yet: the account could not be read.";
  const held = fresh.status === HELD;
  const now = held ? `A hold is in place on ${name}.` : `No hold is in place on ${name}.`;
  if (!unknown) return now;
  if (held === (verb === "hold")) return `${now} Press "Check again" to confirm that your action is the one that did it.`;
  return `Whether a hold is in place is not known yet. The account ${held ? "still showed a hold" : "showed no hold"} `
    + `when it was read just now, and your action may still be applied. Press "Check again".`;
}

const CONFIRM = { hold: "Place hold", lift: "Lift hold" };
const SENT_WORDS = {
  hold: { done: "Your hold was placed.", noop: "Nothing changed: a hold was already in place." },
  lift: { done: "Your lift was applied.", noop: "Nothing changed: there was no hold to lift." },
};
const newKey = () => `payout-hold-${globalThis.crypto?.randomUUID?.()
  || `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;

const button = "px-3 py-1 rounded-md border border-equinesync-graphite/30 text-[13px] disabled:opacity-50";
const muted = "text-[12px] text-equine-inkMuted";

// `entry` is this account's kept state and `onEntry(account, patch)` changes it (null clears it).
// `readAgain(account)` re-reads the account and the roster and answers the account, or null when it could not be read.
export default function KycPayoutHold({ account, name, detail, entry, onEntry, readAgain }) {
  const kept = { ...EMPTY, ...entry };
  const held = detail ? detail.status === HELD : null;
  // An unconfirmed action keeps its own verb; otherwise the verb is the one the account calls for now.
  const verb = kept.unknown || kept.busy || held === null ? kept.verb : (held ? "lift" : "hold");
  const same = kept.verb === verb;  // what was typed for a hold is not offered as the reason for a lift
  const reason = same ? kept.reason : "";
  const until = same ? kept.until : "";
  const confirming = same && kept.step === "confirm";
  const heading = useRef(null);
  const reviewed = useRef(false);

  useEffect(() => {
    if (confirming && reviewed.current) heading.current?.focus();
    reviewed.current = false;
  }, [confirming]);

  // Every edit returns to the form: a step left over from the other verb must not become this one's confirmation.
  const edit = (patch) => onEntry(account, { verb, reason, until, step: "edit", notice: null, ...patch });

  const review = (event) => {
    event.preventDefault();
    const ends = verb === "hold" && until ? new Date(until) : null;
    if (ends && !(ends.getTime() > Date.now())) {
      edit({ notice: "Choose an end date that is still to come, or leave it empty." });
      return;
    }
    const payload = { action: verb, reason: reason.trim() };
    if (ends) payload.expires_at = ends.toISOString();
    const body = JSON.stringify(payload);
    reviewed.current = true;
    edit({ step: "confirm", body, key: kept.key && kept.body === body ? kept.key : newKey() });
  };

  const send = async () => {
    if (kept.busy) return;
    const { key, body, unknown: wasUnknown } = kept;
    const again = wasUnknown ? "Check again" : CONFIRM[verb];
    onEntry(account, { busy: true, notice: null });
    let result;
    let said;
    let rereads = true;
    try {
      const { data } = await api.post(`/admin/billing/kyc/accounts/${account.kind}/${account.id}/override`,
        JSON.parse(body), { headers: { "Idempotency-Key": key } });
      result = "done";
      said = SENT_WORDS[verb][data?.noop ? "noop" : "done"];
    } catch (error) {
      result = outcomeOf(error, wasUnknown);
      if (result === "settled") said = SETTLED_WORDS[error.response.data.detail.code];
      else if (result === "refused") {
        said = refusedText(error, again);
        rereads = error?.response?.status === 409;
      } else {
        said = privilegedSessionCode(error) === "step_up_required"
          ? "Your action is not confirmed yet. Enter your authenticator code in the box that opened."
          : "Your action is not confirmed yet: its answer was lost or is still being worked out.";
      }
    }
    const unknown = result === "unknown";
    const fresh = rereads ? await readAgain(account) : undefined;
    const notice = rereads ? `${said} ${standingText({ verb, name, fresh, unknown })}` : said;
    if (result === "done") onEntry(account, { ...EMPTY, notice });
    else if (result === "settled") onEntry(account, { busy: false, unknown: false, step: "edit", key: null, body: null, notice });
    else onEntry(account, { busy: false, unknown, notice });
  };

  const startOver = () => { onEntry(account, null); readAgain(account); };

  // The server says whether this reader may use the controls. While the account is being read, or its read failed,
  // what is already under way stays on the screen; nothing new can be started.
  const allowed = detail ? detail.override_enabled === true : Boolean(entry);
  if (!allowed && !kept.notice) return null;

  const hold = detail?.eligibility?.admin_hold;
  const payload = kept.body ? JSON.parse(kept.body) : null;
  const nothingToHold = detail?.status === NOT_STARTED && !kept.unknown && !kept.busy;
  return (
    <section className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4" data-testid="admin-billing-kyc-hold"
             aria-label={`Hold on new payments to ${name}`}>
      <h2 className="text-[13.5px] text-equinesync-graphite mb-1">Hold on new payments · {name}</h2>
      {allowed && (
        <p className={`${muted} mb-3`} data-testid="admin-billing-kyc-hold-means">
          A hold stops new payments to this payee. Money already collected still pays out. A payment page that is already open can still be paid.
        </p>
      )}
      {allowed && nothingToHold && (
        <p className="text-[12.5px] text-equinesync-graphite/85" data-testid="admin-billing-kyc-hold-none">
          This payee has not started payment setup, so there is nothing to hold yet.
        </p>
      )}
      {allowed && !nothingToHold && verb === "lift" && hold && held && (
        <p className="text-[12.5px] text-equinesync-graphite/85 mb-3" data-testid="admin-billing-kyc-hold-current">
          A hold is in place{hold.placed_at ? `, placed ${whenText(hold.placed_at)}` : ""}. {hold.expires_at
            ? `It ends ${whenText(hold.expires_at)}.` : "It has no end date."} Reason: {hold.reason}
        </p>
      )}
      {allowed && !nothingToHold && verb && !confirming && (
        <form onSubmit={review} data-testid="admin-billing-kyc-hold-form">
          <label className="block text-[12.5px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-hold-reason">
            {verb === "hold" ? "Why place a hold (required, kept in the billing log)" : "Why lift the hold (required, kept in the billing log)"}
          </label>
          <input id="kyc-hold-reason" value={reason} onChange={(e) => edit({ reason: e.target.value })} maxLength={2000}
                 required disabled={!detail} data-testid="admin-billing-kyc-hold-reason"
                 className="w-full border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[13px] mb-2" />
          {verb === "hold" && (
            <>
              <label className="block text-[12.5px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-hold-until">
                End date (optional, your time). Leave it empty to keep the hold until someone lifts it.
              </label>
              <input id="kyc-hold-until" type="datetime-local" value={until} onChange={(e) => edit({ until: e.target.value })}
                     disabled={!detail} data-testid="admin-billing-kyc-hold-until"
                     className="border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[13px] mb-2" />
            </>
          )}
          <div>
            <button type="submit" disabled={!detail || reason.trim().length < REASON_MIN} className={button}
                    data-testid="admin-billing-kyc-hold-review">
              {verb === "hold" ? "Review hold" : "Review lift"}
            </button>
          </div>
        </form>
      )}
      {allowed && !nothingToHold && confirming && payload && (
        <div role="group" aria-labelledby="kyc-hold-confirm" data-testid="admin-billing-kyc-hold-confirm">
          <h3 id="kyc-hold-confirm" ref={heading} tabIndex={-1} className="text-[13.5px] text-equinesync-graphite mb-1">
            {verb === "hold" ? `Place a hold on ${name}?` : `Lift the hold on ${name}?`}
          </h3>
          <p className="text-[12.5px] text-equinesync-graphite/85 mb-1">
            {verb === "hold"
              ? `New payments to ${name} stop until ${payload.expires_at ? whenText(payload.expires_at) : "someone lifts the hold"}.`
              : `EquineSync stops refusing new payments to ${name}. Whether the payee can take them then depends on their Stripe account.`}
          </p>
          <p className="text-[12.5px] text-equinesync-graphite/85 mb-2">Reason: {payload.reason}</p>
          <div className="flex gap-2">
            <button type="button" onClick={send} disabled={kept.busy || (!kept.unknown && !detail)} className={button}
                    data-testid="admin-billing-kyc-hold-send">
              {kept.busy ? "Working…" : kept.unknown ? "Check again" : CONFIRM[verb]}
            </button>
            {kept.unknown
              ? <button type="button" onClick={startOver} disabled={kept.busy} className={button} data-testid="admin-billing-kyc-hold-start-over">Start over</button>
              : <button type="button" onClick={() => edit({})} disabled={kept.busy} className={button} data-testid="admin-billing-kyc-hold-back">Go back</button>}
          </div>
          {kept.unknown && !kept.busy && (
            <p className={`${muted} mt-2`}>"Check again" repeats the same action and cannot apply it twice. "Start over" lets go of it and reads the account again.</p>
          )}
        </div>
      )}
      <div role="status" className="text-[12.5px] text-equinesync-graphite/85 mt-2" data-testid="admin-billing-kyc-hold-notice">{kept.notice}</div>
    </section>
  );
}
