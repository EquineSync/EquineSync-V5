import React, { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { amendmentRefusal } from "../lib/amendmentRefusal";

// FF-30-R009 PR B (COMMS_FEATURES=agreement_amendments, with signature sending on): a change proposed to an agreement
// this person signed (core/agreement_amendments.py). They read what changes and when, the changed lines and both texts,
// then approve or decline against the exact terms shown (terms_hash). Approving changes nothing yet: the change takes
// effect only once the updated agreement is signed, and signing is presented as live only when sending is
// (FD-2026-09-20-21, the read's signing_live).
const OUTCOME = {
  approved: "You approved this change. Nothing changes until you sign the updated agreement.",
  declined: "You declined this change. Your signed agreement stays as it is.",
};

export default function AmendmentDecision({ doc, onDecided }) {
  const [open, setOpen] = useState(false);
  const [change, setChange] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // A saved decision is kept here, so it reads as made even if the list read after it fails and still has the change.
  const [decided, setDecided] = useState(null);
  const root = useRef(null);
  const outcome = useRef(null);
  const regionId = useId();
  useEffect(() => {
    // The decision's button is gone: focus moves to what it did, unless the person has moved it elsewhere meanwhile.
    const active = document.activeElement;
    if (decided && (!active || active === document.body || root.current?.contains(active))) outcome.current?.focus();
  }, [decided]);
  if (!doc?.amendment_waiting && !decided) return null;
  const url = `/owner-portal/documents/${encodeURIComponent(doc.id)}/amendment`;

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (!next) return;
    setError(null);
    setLoading(true);
    try {
      const { data } = await api.get(url);
      setChange(data);
    } catch (err) {
      setChange(null);
      setError(amendmentRefusal(err, "The proposed change couldn't be loaded. Try again."));
    } finally {
      setLoading(false);
    }
  };

  const decide = async accept => {
    if (busy || !change) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`${url}/${change.number}/decision`, { accept, terms_hash: change.terms_hash });
    } catch (err) {
      setError(amendmentRefusal(err, "Your decision couldn't be saved. Try again."));
      // Whatever changed meanwhile (decided elsewhere, withdrawn, the terms on record), the list says it next.
      await onDecided?.();
      return;
    } finally {
      setBusy(false);
    }
    setDecided(accept ? "approved" : "declined");
    toast.success(accept ? "Approved. The barn prepares the updated agreement for you to sign." : "Declined.");
    await onDecided?.();
  };

  if (decided) {
    return (
      <div ref={root} className="mt-3">
        <p ref={outcome} tabIndex={-1} className="text-[12.5px] text-equine-ink">{OUTCOME[decided]}</p>
      </div>
    );
  }

  const status = loading ? "Loading the proposed change…" : open && change ? "The proposed change is shown below." : "";

  return (
    <div ref={root} className="mt-3 space-y-2">
      <button type="button" onClick={toggle} aria-expanded={open} aria-controls={regionId}
        aria-label={`Review the proposed change: ${doc.display_name || "Document"}`}
        className="btn-secondary text-[12px] py-2 px-4 min-h-11">
        {open ? "Hide the proposed change" : "Review the proposed change"}
      </button>
      {/* Always present, so the change in its words is announced; the agreement texts stay outside it. */}
      <p role="status" className={loading ? "text-[12.5px] text-equine-inkMuted" : "sr-only"}>{status}</p>
      {open && (
        <div id={regionId} className="space-y-2 rounded-xl border border-equine-hairline p-3">
          {change && (
            <>
              <p className="font-medium text-equine-ink">A change to this agreement is proposed</p>
              <p className="text-[13px] text-equine-ink break-words">{change.effects}</p>
              <p className="text-[12.5px] text-equine-ink">
                {`It would take effect ${fmtDate(change.effective_from)}, or the day you sign the updated agreement if that's later.`}
              </p>
              {Array.isArray(change.changed_lines) ? (
                <ul aria-label="Lines that change" className="space-y-1">
                  {change.changed_lines.map((line, index) => (
                    <li key={index} className="text-[12.5px] text-equine-ink break-words">
                      {"removed" in line && <div>Removed: {line.removed}</div>}
                      {"added" in line && <div>Added: {line.added}</div>}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-[12.5px] text-equine-ink">These texts can't be compared line by line here. Read both in full below.</p>
              )}
              <details>
                <summary className="cursor-pointer text-[12.5px] text-equine-ink min-h-11">The text you signed (version {change.before?.version})</summary>
                <pre className="whitespace-pre-wrap text-[12.5px] text-equine-ink">{change.before?.text}</pre>
              </details>
              <details>
                <summary className="cursor-pointer text-[12.5px] text-equine-ink min-h-11">The proposed text (version {change.after?.version})</summary>
                <pre className="whitespace-pre-wrap text-[12.5px] text-equine-ink">{change.after?.text}</pre>
              </details>
              <p className="text-[12.5px] text-equine-ink">
                {"Approving doesn't change your agreement yet. Nothing changes until you sign the updated agreement. "}
                {change.signing_live
                  ? "The barn will send you the updated agreement to sign by email."
                  : "Signing isn't set up here yet: the barn will tell you how it will be signed."}
              </p>
              <div className="flex flex-wrap gap-2">
                <button type="button" onClick={() => decide(true)} aria-disabled={busy || undefined}
                  className="btn-primary text-[12px] py-2 px-4 min-h-11 aria-disabled:opacity-50">Approve the change</button>
                <button type="button" onClick={() => decide(false)} aria-disabled={busy || undefined}
                  className="btn-secondary text-[12px] py-2 px-4 min-h-11 aria-disabled:opacity-50">Decline the change</button>
              </div>
            </>
          )}
          {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
        </div>
      )}
    </div>
  );
}
