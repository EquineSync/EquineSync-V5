import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { amendmentRefusal } from "../lib/amendmentRefusal";

// FF-30-R009 PR B (COMMS_FEATURES=agreement_amendments, with signature sending on): a change proposed to an agreement
// this person signed (core/agreement_amendments.py). They read what changes and when, the changed lines and both texts,
// then approve or decline against the exact terms shown (terms_hash). Approving changes nothing yet: the change takes
// effect only once the updated agreement is signed, and signing is presented as live only when sending is
// (FD-2026-09-20-21, the read's signing_live). A minor's agreement is decided by any one of its verified guardians, never
// the minor (PR C2b, the read's by_guardian): the words say so, and that the first decision counts.
const OUTCOME = {
  approved: "You approved this change. Nothing changes until you sign the updated agreement.",
  declined: "You declined this change. Your signed agreement stays as it is.",
  gone: "This change is no longer waiting for your decision.",
};
const GUARDIAN_OUTCOME = {
  approved: "You approved this change. Nothing changes until a guardian signs the updated agreement.",
  declined: "You declined this change. The signed agreement stays as it is.",
  gone: "This change is no longer waiting for your decision. Another of the child's guardians may have decided it.",
};
const REPLACED = "The change you were deciding on was replaced. The newest proposed change is shown below.";
const PAST_DATE = "This change can no longer be approved: its date has passed.";

// onOutcome: told whether an outcome (approved, declined or gone) is shown now, so the card around it says nothing
// beside it (CodeRabbit on #2077).
export default function AmendmentDecision({ doc, onDecided, onOutcome }) {
  const [open, setOpen] = useState(false);
  const [change, setChange] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // What happened to the change, and its number: kept so it still reads once the list read next no longer has the change
  // (or that read fails and still names it). A different change named by the list takes its place.
  const [outcome, setOutcome] = useState(null);
  const root = useRef(null);
  const outcomeRef = useRef(null);
  const review = useRef(null);
  const [focusReview, setFocusReview] = useState(false);
  // An approval refused for its date takes the Approve button away: focus that was on it moves to Decline.
  const decline = useRef(null);
  const [focusDecline, setFocusDecline] = useState(false);
  const latestRead = useRef(0);
  const regionId = useId();
  const url = `/owner-portal/documents/${encodeURIComponent(doc?.id)}/amendment`;
  const waitingNumber = doc?.amendment_waiting?.number;

  // Only the newest read is shown: an older one landing later changes nothing. Answers { data }, { failed } or null
  // (overtaken).
  const read = useCallback(async () => {
    const mine = ++latestRead.current;
    setLoading(true);
    try {
      const { data } = await api.get(url);
      if (mine !== latestRead.current) return null;
      setChange(data);
      return { data };
    } catch (err) {
      return mine === latestRead.current ? { failed: err } : null;
    } finally {
      if (mine === latestRead.current) setLoading(false);
    }
  }, [url]);

  // Read the change afresh: nothing earlier is offered meanwhile, and a failure says so with a way to try again.
  const reload = useCallback(async () => {
    setError(null);
    setChange(null);
    const got = await read();
    if (got?.failed) setError(amendmentRefusal(got.failed, "The proposed change couldn't be loaded. Try again."));
  }, [read]);

  const shown = useRef({});
  shown.current = { open, number: change?.number, outcomeNumber: outcome?.number };
  useEffect(() => {
    // The list names another change than the one decided, shown or still being read here.
    const { open: isOpen, number, outcomeNumber } = shown.current;
    if (!waitingNumber) return;
    if (outcomeNumber && waitingNumber !== outcomeNumber) {
      // Focus moves to the card's review once the outcome gives way: from the outcome, from this card, or from the
      // page, where it lands when an outcome answered late replaced the control it was on (CodeRabbit on #2077).
      // Never from where the person moved it outside the card.
      const active = document.activeElement;
      if (!active || active === document.body || root.current?.contains(active)) setFocusReview(true);
      setOutcome(null);
      setOpen(false);
      setChange(null);
    } else if (isOpen && !outcomeNumber && waitingNumber !== number) {
      reload();
    }
    // Run again when an outcome is set: a decision answered after the list already names a newer change gives way to
    // it (CodeRabbit on #2068).
  }, [waitingNumber, reload, outcome?.number]);

  useEffect(() => { onOutcome?.(Boolean(outcome)); }, [outcome, onOutcome]);

  useEffect(() => {
    // The decision's controls are gone: focus moves to what happened, unless the person moved it elsewhere meanwhile.
    const active = document.activeElement;
    if (outcome && (!active || active === document.body || root.current?.contains(active))) outcomeRef.current?.focus();
  }, [outcome]);

  useEffect(() => {
    if (focusReview && !outcome && review.current) {
      review.current.focus();
      setFocusReview(false);
    }
  }, [focusReview, outcome]);
  useEffect(() => {
    if (!focusDecline || change?.approvable !== false) return;
    setFocusDecline(false);
    const active = document.activeElement;
    // Only when focus went with the removed Approve (to the page): never from where the person moved it, in this card
    // or elsewhere (CodeRabbit on #2068).
    if (!active || active === document.body) decline.current?.focus();
  }, [focusDecline, change]);
  if (!doc?.amendment_waiting && !outcome) return null;

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    setError(null);
    if (!next) {
      setLoading(false);   // closed, it says nothing is loading; a read still in flight fills only its region
      return;
    }
    await reload();
  };

  const decide = async accept => {
    if (busy || !change) return;
    const deciding = change;
    setBusy(true);
    setError(null);
    try {
      await api.post(`${url}/${deciding.number}/decision`, { accept, terms_hash: deciding.terms_hash });
    } catch (err) {
      // Whatever changed meanwhile (decided elsewhere, withdrawn, replaced, the terms on record) is read again first.
      const message = amendmentRefusal(err, "Your decision couldn't be saved. Try again.");
      const got = await read();
      if (got?.failed?.response?.status === 404) {
        setOutcome({ kind: "gone", number: deciding.number, guardian: deciding.by_guardian });
      }
      else if (got?.data && got.data.number !== deciding.number) setError(REPLACED);
      // Its date passed meanwhile: said in the signer's words, not the server's "propose it again".
      else if (accept && got?.data?.approvable === false) {
        setError(PAST_DATE);
        setFocusDecline(true);
      }
      else setError(message);
      setBusy(false);
      await onDecided?.();
      return;
    }
    setBusy(false);
    setOutcome({ kind: accept ? "approved" : "declined", number: deciding.number, guardian: deciding.by_guardian });
    toast.success(!accept ? "Declined."
      : !deciding.signing_live ? "Approved. The barn will tell you how the updated agreement will be signed."
        : deciding.by_guardian ? "Approved. The barn will send each guardian the updated agreement to sign by email."
          : "Approved. The barn will send you the updated agreement to sign by email.");
    await onDecided?.();
  };

  if (outcome) {
    return (
      <div ref={root} className="mt-3">
        <p ref={outcomeRef} tabIndex={-1} className="text-sm text-equine-ink">
          {(outcome.guardian ? GUARDIAN_OUTCOME : OUTCOME)[outcome.kind]}
        </p>
      </div>
    );
  }

  const status = loading ? "Loading the proposed change…" : open && change ? "The proposed change is shown below." : "";

  return (
    <div ref={root} className="mt-3 space-y-2">
      <button type="button" ref={review} data-amendment-review onClick={toggle} aria-expanded={open} aria-controls={regionId}
        aria-label={`${open ? "Hide the Proposed Change" : "Review the Proposed Change"}: ${doc.display_name || "Document"}`}
        className="btn-secondary text-sm py-2 px-4 min-h-11">
        {open ? "Hide the Proposed Change" : "Review the Proposed Change"}
      </button>
      {/* Always present, so the change in its words is announced; the agreement texts stay outside it. */}
      <p role="status" className={loading ? "text-sm text-equine-inkMuted" : "sr-only"}>{status}</p>
      {open && (
        <div id={regionId} className="space-y-2 rounded-xl border border-equine-hairline p-3">
          {change && (
            <>
              <p className="font-medium text-equine-ink">A change to this agreement is proposed</p>
              {change.by_guardian && (
                <p className="text-sm text-equine-ink">
                  Any of the child's guardians may decide this change, and the first decision counts.
                </p>
              )}
              <p className="text-sm text-equine-ink break-words whitespace-pre-wrap">{change.effects}</p>
              {change.approvable !== false && (
                <p className="text-sm text-equine-ink">
                  {`It would take effect ${fmtDate(change.effective_from)}, or the day ${change.by_guardian ? "a guardian signs" : "you sign"} the updated agreement if that's later.`}
                </p>
              )}
              {Array.isArray(change.changed_lines) ? (
                <ul aria-label="Lines that change" className="space-y-1">
                  {change.changed_lines.map((line, index) => (
                    <li key={index} className="text-sm text-equine-ink break-words">
                      {"removed" in line && <div>Removed: {line.removed}</div>}
                      {"added" in line && <div>Added: {line.added}</div>}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-equine-ink">These texts are too long, or differ in more than 400 lines, to compare line by line here. Read both in full below.</p>
              )}
              <details>
                <summary className="cursor-pointer text-sm text-equine-ink min-h-11">{change.by_guardian ? "The text signed" : "The text you signed"} (version {change.before?.version})</summary>
                <pre className="whitespace-pre-wrap text-sm text-equine-ink">{change.before?.text}</pre>
              </details>
              <details>
                <summary className="cursor-pointer text-sm text-equine-ink min-h-11">The proposed text (version {change.after?.version})</summary>
                <pre className="whitespace-pre-wrap text-sm text-equine-ink">{change.after?.text}</pre>
              </details>
              {change.approvable !== false && <p className="text-sm text-equine-ink">
                {change.by_guardian
                  ? "Approving doesn't change the agreement yet. Nothing changes until a guardian signs the updated agreement. "
                  : "Approving doesn't change your agreement yet. Nothing changes until you sign the updated agreement. "}
                {!change.signing_live ? "Signing isn't set up here yet: the barn will tell you how it will be signed."
                  : change.by_guardian ? "The barn will send each guardian the updated agreement to sign by email; the first signature counts."
                    : "The barn will send you the updated agreement to sign by email."}
              </p>}
              {change.approvable === false && (
                // An approval is refused once its date has passed (the read's approvable); a decline is still taken.
                <p className="text-sm text-equine-ink">
                  {`This change can no longer be approved: its date has passed. You can decline it; ${change.by_guardian ? "the" : "your"} signed agreement stands.`}
                </p>
              )}
              <div className="flex flex-wrap gap-2">
                {change.approvable !== false && (
                  <button type="button" onClick={() => decide(true)} aria-disabled={busy || undefined}
                    className="btn-primary text-sm py-2 px-4 min-h-11 aria-disabled:opacity-50">Approve the Change</button>
                )}
                <button type="button" ref={decline} onClick={() => decide(false)} aria-disabled={busy || undefined}
                  className="btn-secondary text-sm py-2 px-4 min-h-11 aria-disabled:opacity-50">Decline the Change</button>
              </div>
            </>
          )}
          {error && <div role="alert" className="text-sm text-equine-clay">{error}</div>}
          {error && !change && !loading && (
            <button type="button" onClick={reload} className="btn-secondary text-sm py-2 px-4 min-h-11">
              Load the Proposed Change Again
            </button>
          )}
        </div>
      )}
    </div>
  );
}
