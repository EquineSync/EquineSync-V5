// The reviews recorded on one payee's payout account, and the form that records one, on the billing page's KYC tab.
//
// A review is kept for good and cannot be edited or removed here, so sending one twice must not file two. The rules
// are the hold panel's (KycPayoutHold): one Idempotency-Key per review, kept with its body through a refusal or a lost
// answer, and dropped when the review is settled, changed or let go of. What is kept per account belongs to the page.
// Unlike a hold, a second review under a new key is always filed. Leaving the page loses the key, so the form says to
// stay until a review is confirmed, and every way of letting go of one points to the list.
import React, { useRef } from "react";
import { api } from "../../lib/api";
import { adminErrorText } from "../../lib/adminErrorText";
import { OPEN_CODES, button, muted, needsCode, newKey, outcomeOf, refusedOutright, whenText } from "./KycPayoutHold";

const NOTE_MIN = 3;
const NOTE_MAX = 2000;
const LIST_MAX = 100;  // the account's read returns its latest 100 reviews
const OUTCOMES = { cleared: "Cleared", needs_follow_up: "Needs follow-up", escalate: "Escalate" };
const EMPTY = { outcome: "", note: "", key: null, body: null, busy: false, unknown: false, said: null, badOutcome: false, badNote: false, tied: false };

const LOOK = "look at the list before you record it again.";

const sentence = (text) => (/[.!?]$/.test(text) ? text : `${text}.`);

// A 422 is a list of what is wrong with the form: every message is shown.
function refusal(error) {
  if (error?.notSent) return sentence(error.message);
  const detail = error?.response?.data?.detail;
  const listed = Array.isArray(detail) ? detail.map((d) => d?.msg).filter(Boolean).map(sentence).join(" ") : "";
  return sentence(listed || adminErrorText(error, "The request was refused."));
}

const refusedText = (error) => (needsCode(error)
  ? 'Enter your authenticator code in the box that opened, then press "Record review" again. Nothing was recorded yet.'
  : `Not recorded. ${refusal(error)}`);

function unconfirmedText(error, wasUnknown) {
  const again = 'Press "Check again" to confirm it.';
  if (needsCode(error)) return `Your review is not confirmed yet. Enter your authenticator code in the box that opened. ${again}`;
  if (wasUnknown && refusedOutright(error)) return `This check was refused: ${refusal(error)} Your review is not confirmed yet.`;
  if (OPEN_CODES.has(error?.response?.data?.detail?.code)) {
    return `Your review is not confirmed yet: the server is still working it out. ${again}`;
  }
  return `Your review is not confirmed yet: its answer was lost or is still being worked out. ${again}`;
}

const words = (value, none) => (value ? String(value).replace(/_/g, " ") : none);

// `entry` is this account's kept state. `onEntry(account, patch)` changes it; `onAnswer(account, patch)` changes it and
// has the account read again. `detail` is the account as last read, or null while it is being read or when that `failed`.
export default function KycReviews({ account, name, detail, failed, entry, onEntry, onAnswer }) {
  const kept = { ...EMPTY, ...entry };
  const heading = useRef(null);
  const outcomeField = useRef(null);
  const noteField = useRef(null);
  const sending = useRef(false);
  const offered = useRef(null);  // not known until the account is first read
  // The server says whether this reader may record one. While the account is being read again, or that read failed, the
  // form stays as it was last offered, so the keyboard is not moved out of it; nothing new can be sent.
  if (detail) offered.current = detail.review_enabled === true;
  const allowed = detail ? offered.current : offered.current ?? Boolean(entry);
  // words that name the form or its button go when they do
  const said = allowed || !(kept.unknown || kept.tied) ? kept.said : null;

  const edit = (patch) => onEntry(account, { said: null, badOutcome: false, badNote: false, tied: false, ...patch });
  const waiting = kept.busy || (!kept.unknown && !detail);

  const record = async (event) => {
    event.preventDefault();
    if (waiting || sending.current) return;
    let { key, body } = kept;
    if (!kept.unknown) {
      const note = kept.note.trim();
      const length = [...note].length;  // characters, as the server counts them
      const badOutcome = !kept.outcome;
      const badNote = length < NOTE_MIN || length > NOTE_MAX;
      if (badOutcome || badNote) {
        (badOutcome ? outcomeField : noteField).current?.focus();
        edit({ badOutcome, badNote, tied: true, said: [badOutcome && "Choose an outcome.", badNote
          && `Write a note of 3 to 2,000 characters. Yours has ${length.toLocaleString("en-US")}.`].filter(Boolean).join(" ") });
        return;
      }
      const next = JSON.stringify({ outcome: kept.outcome, note });
      key = kept.key && kept.body === next ? kept.key : newKey("payout-review");
      body = next;
    }
    const wasUnknown = kept.unknown;
    sending.current = true;
    edit({ busy: true, key, body });
    try {
      await api.post(`/admin/billing/kyc/accounts/${account.kind}/${account.id}/review`, JSON.parse(body),
        { headers: { "Idempotency-Key": key } });
      onAnswer(account, { ...EMPTY, said: "Your review was recorded." });
    } catch (error) {
      const result = outcomeOf(error, wasUnknown);
      if (result === "settled") {
        // a mismatch is about this attempt: it does not say what became of an earlier one that was lost
        const lost = wasUnknown && error.response.data.detail.code === "admin_action_mismatch";
        onAnswer(account, { busy: false, unknown: false, key: null, body: null, said: lost
          ? `Your earlier review can no longer be confirmed from here. It may have been recorded: ${LOOK}`
          : "Not recorded. Check the account and record your review again." });
      } else if (result === "unknown") {
        onAnswer(account, { busy: false, unknown: true, said: unconfirmedText(error, wasUnknown) });
      } else {
        // the account, or what this reader may do, is not as it was shown: read it again
        const changed = !needsCode(error) && [403, 404, 409].includes(error?.response?.status);
        (changed ? onAnswer : onEntry)(account, { busy: false, said: refusedText(error), tied: needsCode(error) });
      }
    } finally {
      sending.current = false;
    }
  };

  const startOver = () => {
    heading.current?.focus();  // the button that was pressed goes
    onAnswer(account, { ...EMPTY, said: `You let go of a review that was not confirmed. It may still be recorded: ${LOOK}` });
  };

  const reviews = detail?.reviews || [];
  const locked = kept.busy || kept.unknown;  // what was sent stays as it was sent
  const described = (bad, hint) => [hint, bad && "kyc-review-notice"].filter(Boolean).join(" ") || undefined;
  return (
    <section className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4" data-testid="admin-billing-kyc-reviews"
             aria-label={`Reviews of ${name}`}>
      <h2 ref={heading} tabIndex={-1} className="text-[13.5px] text-equinesync-graphite mb-1">Reviews · {name}</h2>
      {allowed && (
        <form onSubmit={record} noValidate className="mb-3" data-testid="admin-billing-kyc-review-form">
          <p className={`${muted} mb-2`} data-testid="admin-billing-kyc-review-means">
            A review is a record only. It doesn't place or lift a hold, change anything at Stripe, or notify anyone.
            {" "}Once recorded, it can't be edited or removed here.
          </p>
          <label className="block text-[12.5px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-review-outcome">Outcome</label>
          <select id="kyc-review-outcome" ref={outcomeField} aria-required="true" value={kept.outcome} onChange={(e) => edit({ outcome: e.target.value })}
                  disabled={locked} aria-invalid={kept.badOutcome} aria-describedby={described(kept.badOutcome)}
                  data-testid="admin-billing-kyc-review-outcome"
                  className="border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[13px] mb-2">
            <option value="">Choose an outcome</option>
            {Object.entries(OUTCOMES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <label className="block text-[12.5px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-review-note">Note (3 to 2,000 characters)</label>
          <textarea id="kyc-review-note" ref={noteField} aria-required="true" value={kept.note} onChange={(e) => edit({ note: e.target.value })} rows={3}
                    readOnly={locked} aria-invalid={kept.badNote} aria-describedby={described(kept.badNote, "kyc-review-hint")}
                    data-testid="admin-billing-kyc-review-note"
                    className="w-full border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[13px]" />
          <p id="kyc-review-hint" className={`${muted} mb-2`}>Don't include ID numbers or document details.</p>
          <div className="flex gap-2">
            {/* aria-disabled, not disabled: the keyboard stays on the button while its answer is awaited */}
            <button type="submit" aria-disabled={waiting || undefined} className={button} data-testid="admin-billing-kyc-review-send">
              {kept.busy ? "Working…" : kept.unknown ? "Check again" : "Record review"}
            </button>
            {kept.unknown && (
              <button type="button" onClick={startOver} disabled={kept.busy} className={button}
                      data-testid="admin-billing-kyc-review-start-over">Start over</button>
            )}
          </div>
          {kept.unknown && !kept.busy && (
            <p className={`${muted} mt-2`}>"Check again" sends the same review and cannot record it twice. "Start over" lets go of it; it may still be recorded after that. Use it if every check is refused. Stay on this page until the review is confirmed: if you leave, look at the list before you record it again.</p>
          )}
        </form>
      )}
      {!allowed && kept.unknown && (
        <p className="text-[12.5px] text-equinesync-graphite/85 mb-2" data-testid="admin-billing-kyc-review-cannot">
          You can no longer record reviews, so your last one can't be confirmed from here. Look for it in the list.
        </p>
      )}
      <div id="kyc-review-notice" role="status" className="text-[12.5px] text-equinesync-graphite/85 mb-2" data-testid="admin-billing-kyc-review-notice">
        {said}
      </div>
      {!detail && (
        <p className={muted} data-testid="admin-billing-kyc-reviews-unread">
          {failed ? "The reviews could not be read." : "Reading the reviews…"}
        </p>
      )}
      {detail && reviews.length === 0 && <p className={muted} data-testid="admin-billing-kyc-reviews-none">No reviews recorded.</p>}
      {reviews.length > 0 && (
        <ul data-testid="admin-billing-kyc-reviews-list">
          {reviews.map((r) => (
            <li key={r.id} className="border-t border-equinesync-graphite/10 py-2 text-[12.5px] text-equinesync-graphite/85">
              <div className="text-equinesync-graphite">{OUTCOMES[r.outcome] || words(r.outcome, "Outcome not recorded")} · {r.created_at ? whenText(r.created_at) : "date not recorded"}</div>
              <div className={muted}>Reviewer's role: {words(r.reviewed_by_platform_role, "not recorded")} · Account's status then: {words(r.status_at_review, "not recorded")}</div>
              <div className="whitespace-pre-wrap break-words">{r.note}</div>
            </li>
          ))}
        </ul>
      )}
      {reviews.length >= LIST_MAX && <p className={muted} data-testid="admin-billing-kyc-reviews-more">Only the latest 100 reviews are shown.</p>}
    </section>
  );
}
