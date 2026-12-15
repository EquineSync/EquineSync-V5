// Place or lift a hold on one payee's new payments, from the billing page's KYC tab.
//
// The server applies one action once per Idempotency-Key (backend/core/admin_action_claims.py). So one key is made
// when the operator reviews an action, before anything is sent, and the same key and body are sent again after a lost
// answer, a refusal or the authenticator step. It goes when the action is settled or the operator changes it.
//
// What is kept per account (the reason, the end date, the key and what happened to the action) belongs to the page,
// not to this panel: closing the account or opening another must not lose a key whose action is still unconfirmed.
// Leaving the page does lose it. A new action is then safe to send: the server settles the earlier one first, or
// answers that the hold is already as asked. Whether a hold is in place is never kept: it is always said from the
// account as it was last read, so it cannot go on being said after it stops being true.
import React, { useEffect, useRef, useState } from "react";
import { api, parseDate } from "../../lib/api";
import { adminErrorText } from "../../lib/adminErrorText";
import { privilegedSessionCode } from "../../lib/privilegedSession";

const HELD = "admin_hold";
const REASON_MIN = 3;

const EMPTY = { verb: null, reason: "", until: "", step: "edit", key: null, body: null, busy: false, unknown: false, said: null, standing: false, tied: false, badEnd: false };

// The action is over and nothing of it was applied: its key is dropped.
const SETTLED_WORDS = {
  admin_action_target_changed: "Not applied: this account changed before your action could be saved.",
  admin_action_not_applied: "Not applied: a later action on this account was saved first.",
  admin_action_mismatch: "Not applied. Review the action and send it again.",
};
// Refusals with a 4xx status that still leave the action open.
export const OPEN_CODES = new Set(["admin_action_in_progress", "admin_action_unresolved"]);

// This attempt itself applied nothing.
export function refusedOutright(error) {
  const status = error?.response?.status;
  const code = error?.response?.data?.detail?.code;
  return Boolean(error?.notSent) || code === "audit_unavailable"
    || (status >= 400 && status < 500 && status !== 408 && !OPEN_CODES.has(code));
}

// "settled": over, not applied. "refused": this attempt applied nothing. "unknown": it may have been applied.
// Once an attempt may have been applied, a later attempt's refusal says nothing about that one, so only a settled
// answer (or a success) ends it.
export function outcomeOf(error, wasUnknown) {
  if (Object.prototype.hasOwnProperty.call(SETTLED_WORDS, error?.response?.data?.detail?.code)) return "settled";
  return !wasUnknown && refusedOutright(error) ? "refused" : "unknown";
}

export const whenText = (iso) => parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });

export const needsCode = (error) => privilegedSessionCode(error) === "step_up_required";
const END_OR_REASON = "Check the reason and the end date, which must still be to come.";
const refusal = (error) => (error?.notSent ? error.message
  : error?.response?.status === 422 ? END_OR_REASON : adminErrorText(error, "The request was refused."));

function refusedText(error, verb) {
  if (needsCode(error)) {
    return `Enter your authenticator code in the box that opened, then press "${CONFIRM[verb]}" again. Nothing has changed yet.`;
  }
  return `Not applied. ${refusal(error)}`;
}

function unconfirmedText(error, wasUnknown) {
  if (needsCode(error)) return "Your action is not confirmed yet. Enter your authenticator code in the box that opened.";
  if (wasUnknown && refusedOutright(error)) {
    return `This check was refused: ${refusal(error)} Your earlier action is not confirmed yet.`;
  }
  if (OPEN_CODES.has(error?.response?.data?.detail?.code)) {
    return "Your action is not confirmed yet: the server is still working out this action or an earlier one on this account.";
  }
  return "Your action is not confirmed yet: its answer was lost or is still being worked out.";
}

// A hold past its end date no longer refuses payments, whatever the account said when it was read.
const endedAt = (hold) => {
  const ends = hold?.expires_at ? parseDate(hold.expires_at) : null;
  return ends && ends.getTime() <= Date.now() ? whenText(hold.expires_at) : null;
};

// Whether a hold is in place, from the account as it was last read.
export function standingText({ verb, name, detail, failed, unknown, canCheck }) {
  if (!detail) {
    return failed ? "Whether a hold is in place is not known yet: the account could not be read."
      : "Reading the account to see whether a hold is in place.";
  }
  const held = detail.status === HELD;
  const ended = held && endedAt(detail.eligibility?.admin_hold);
  const now = ended ? `The hold on ${name} was due to end ${ended}. Open the account again to see it as it is now.`
    : held ? `A hold is in place on ${name}.` : `No hold is in place on ${name}.`;
  if (!unknown) return now;
  const cannot = "You can no longer place or lift holds, so ask someone who can to check it.";
  if (held === (verb === "hold")) {
    return `${now} ${canCheck ? 'Press "Check again" to confirm that your action is the one that did it.' : cannot}`;
  }
  return `Whether a hold is in place is not known yet. The account ${held ? "still showed a hold" : "showed no hold"} `
    + `when it was last read, and your action may still be applied. ${canCheck ? 'Press "Check again".' : cannot}`;
}

const CONFIRM = { hold: "Place hold", lift: "Lift hold" };
const SENT_WORDS = {
  hold: { done: "Your hold was placed.", noop: "Nothing changed: a hold was already in place." },
  lift: { done: "Your lift was applied.", noop: "Nothing changed: there was no hold to lift." },
};
export const newKey = (action = "payout-hold") => `${action}-${globalThis.crypto?.randomUUID?.()
  || `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;

export const button = "px-3 py-1 rounded-md border border-equinesync-graphite/30 text-[13px] disabled:opacity-50 aria-disabled:opacity-50";
export const muted = "text-[12px] text-equine-inkMuted";

// `entry` is this account's kept state. `onEntry(account, patch)` changes it; `onAnswer(account, patch)` changes it and
// has the account and the roster read again. `detail` is the account as last read, or null while it is being read or
// when that read `failed`.
export default function KycPayoutHold({ account, name, detail, failed, entry, onEntry, onAnswer }) {
  const kept = { ...EMPTY, ...entry };
  const held = detail ? detail.status === HELD : null;
  const open = kept.unknown || kept.busy;  // this action may have been applied, or is being sent
  // An open action keeps its own verb; otherwise the verb is the one the account calls for now.
  const verb = open || held === null ? kept.verb : (held ? "lift" : "hold");
  const same = kept.verb === verb;  // what was typed for a hold is not offered as the reason for a lift
  const reason = same ? kept.reason : "";
  const until = same ? kept.until : "";
  const confirming = same && kept.step === "confirm";
  const panel = useRef(null);
  const heading = useRef(null);
  const reviewed = useRef(false);
  const wasConfirming = useRef(false);
  const sending = useRef(false);
  const section = useRef(null);
  const here = useRef(false);  // the keyboard was last put in this panel

  useEffect(() => {
    // a press on plain text moves no focus, so it is listened for as well
    const moved = (event) => { here.current = Boolean(section.current?.contains(event.target)); };
    document.addEventListener("focusin", moved);
    document.addEventListener("pointerdown", moved);
    return () => { document.removeEventListener("focusin", moved); document.removeEventListener("pointerdown", moved); };
  }, []);
  // When the hold's end date comes while the account is open, draw the panel again so it is not still called in place.
  const [, redraw] = useState(0);
  const ends = held ? detail.eligibility?.admin_hold?.expires_at : null;
  useEffect(() => {
    const wait = ends ? parseDate(ends).getTime() - Date.now() : 0;
    if (!(wait > 0) || wait > 2 ** 31 - 1) return undefined;  // a browser's timer holds about 24 days
    const timer = setTimeout(() => redraw((n) => n + 1), wait + 50);
    return () => clearTimeout(timer);
  }, [ends]);
  useEffect(() => {
    if (confirming && reviewed.current) heading.current?.focus();
    // the button that was pressed has gone with the confirmation: do not leave the keyboard nowhere, and do not take
    // it from someone who has moved on to another part of the page
    if (!confirming && wasConfirming.current && here.current && document.activeElement === document.body) panel.current?.focus();
    reviewed.current = false;
    wasConfirming.current = confirming;
  }, [confirming]);

  // Every edit returns to the form: a step left over from the other verb must not become this one's confirmation.
  const edit = (patch) => onEntry(account, {
    verb, reason, until, step: "edit", said: null, standing: false, tied: false, badEnd: false, ...patch });

  const review = (event) => {
    event.preventDefault();
    if (!detail) return;
    const ends = verb === "hold" && until ? new Date(until) : null;
    if (ends && !(ends.getTime() > Date.now())) {
      edit({ badEnd: true, tied: true, said: "Choose an end date that is still to come, or leave it empty." });
      return;
    }
    const payload = { action: verb, reason: reason.trim() };
    if (ends) payload.expires_at = ends.toISOString();
    const body = JSON.stringify(payload);
    reviewed.current = true;
    edit({ step: "confirm", body, key: kept.key && kept.body === body ? kept.key : newKey() });
  };

  const waiting = kept.busy || (!kept.unknown && !detail);
  const send = async () => {
    if (waiting || sending.current) return;
    sending.current = true;
    const { key, body, unknown: wasUnknown } = kept;
    onEntry(account, { busy: true, said: null, standing: false, tied: false });
    try {
      const { data } = await api.post(`/admin/billing/kyc/accounts/${account.kind}/${account.id}/override`,
        JSON.parse(body), { headers: { "Idempotency-Key": key } });
      onAnswer(account, { ...EMPTY, said: SENT_WORDS[verb][data?.noop ? "noop" : "done"], standing: true });
    } catch (error) {
      const result = outcomeOf(error, wasUnknown);
      if (result === "settled") {
        const { code } = error.response.data.detail;
        // a mismatch is about this attempt: it does not say what became of an earlier one that was lost
        const said = wasUnknown && code === "admin_action_mismatch"
          ? "Your earlier action can no longer be confirmed from here. It may have been applied." : SETTLED_WORDS[code];
        onAnswer(account, { busy: false, unknown: false, step: "edit", key: null, body: null, said, standing: true });
      } else if (result === "unknown") {
        onAnswer(account, { busy: false, unknown: true, said: unconfirmedText(error, wasUnknown), standing: true });
      } else {
        const changed = error?.response?.status === 409;  // the account is not as it was shown: read it again
        (changed ? onAnswer : onEntry)(account, { busy: false, said: refusedText(error, verb), standing: changed, tied: needsCode(error) || error?.response?.status === 422 });
      }
    } finally {
      sending.current = false;
    }
  };

  const startOver = () => onAnswer(account, {
    ...EMPTY, said: "You let go of an action that was not confirmed. It may still be applied.", standing: true });

  // The server says whether this reader may use the controls. While the account is being read, or its read failed,
  // what is already under way stays on the screen; nothing new can be started.
  const allowed = detail ? detail.override_enabled === true : Boolean(entry);
  // Tied words name this verb's button or field, so they go when it does.
  const said = kept.tied && !open && (!same || !allowed) ? null : kept.said;
  if (!allowed && !said) return null;

  const hold = detail?.eligibility?.admin_hold;
  const ended = endedAt(hold);
  const payload = kept.body ? JSON.parse(kept.body) : null;
  const nothingToHold = detail?.has_account === false && !open;  // what the server itself refuses a hold for
  return (
    <section ref={section} className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4" data-testid="admin-billing-kyc-hold"
             aria-label={`Hold on new payments to ${name}`}>
      <h2 ref={panel} tabIndex={-1} className="text-[13.5px] text-equinesync-graphite mb-1">Hold on new payments · {name}</h2>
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
          {ended ? "A hold was in place" : "A hold is in place"}{hold.placed_at ? `, placed ${whenText(hold.placed_at)}` : ""}. {ended
            ? `It was due to end ${ended}. Open the account again to see it as it is now.`
            : hold.expires_at ? `It ends ${whenText(hold.expires_at)}.` : "It has no end date."} Reason: {hold.reason}
        </p>
      )}
      {allowed && !nothingToHold && verb && !confirming && (
        <form onSubmit={review} data-testid="admin-billing-kyc-hold-form">
          <label className="block text-[12.5px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-hold-reason">
            {verb === "hold" ? "Why place a hold (required, kept in the billing log)" : "Why lift the hold (required, kept in the billing log)"}
          </label>
          <input id="kyc-hold-reason" value={reason} onChange={(e) => edit({ reason: e.target.value })} maxLength={2000}
                 required data-testid="admin-billing-kyc-hold-reason"
                 className="w-full border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[13px] mb-2" />
          {verb === "hold" && (
            <>
              <label className="block text-[12.5px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-hold-until">
                End date (optional, your time). Leave it empty to keep the hold until someone lifts it.
              </label>
              <input id="kyc-hold-until" type="datetime-local" value={until} onChange={(e) => edit({ until: e.target.value })}
                     disabled={!detail} data-testid="admin-billing-kyc-hold-until"
                     aria-invalid={kept.badEnd} aria-describedby={kept.badEnd ? "kyc-hold-notice" : undefined}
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
            {/* aria-disabled, not disabled: the keyboard stays on the button while its answer is awaited */}
            <button type="button" onClick={send} aria-disabled={waiting || undefined} className={button}
                    data-testid="admin-billing-kyc-hold-send">
              {kept.busy ? "Working…" : kept.unknown ? "Check again" : CONFIRM[verb]}
            </button>
            {kept.unknown
              ? <button type="button" onClick={startOver} disabled={kept.busy} className={button} data-testid="admin-billing-kyc-hold-start-over">Start over</button>
              : <button type="button" onClick={() => edit({})} disabled={kept.busy} className={button} data-testid="admin-billing-kyc-hold-back">Go back</button>}
          </div>
          {kept.unknown && !kept.busy && (
            <p className={`${muted} mt-2`}>"Check again" repeats the same action and cannot apply it twice. "Start over" lets go of it and reads the account again; the action may still be applied after that. Use it if every check is refused.</p>
          )}
        </div>
      )}
      <div id="kyc-hold-notice" role="status" className="text-[12.5px] text-equinesync-graphite/85 mt-2" data-testid="admin-billing-kyc-hold-notice">
        {said}{said && kept.standing ? ` ${standingText({ verb, name, detail, failed, unknown: kept.unknown, canCheck: allowed })}` : ""}
      </div>
    </section>
  );
}
