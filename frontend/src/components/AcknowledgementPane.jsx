import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

// FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts): an acknowledgement offered to this person in the app. They
// read exactly the text offered (core/acknowledgement_receipts.py checks it against its hash), then accept or refuse
// it, naming the version and hash they read. One response per acknowledgement; it is never a legal signature.
const ANSWERED = { accept: "accepted", refuse: "refused" };
const WORDS = {
  offered: version => `Offered to you in the app (version ${version}). Read it, then accept or refuse it.`,
  accepted: version => `You accepted version ${version} in the app. This isn't a legal signature.`,
  refused: version => `You refused version ${version} in the app.`,
  // Answered elsewhere, and neither its own record nor the list could be read again: never "offered" with no way to answer.
  elsewhere: () => "You've already answered this acknowledgement. Refresh to see your answer.",
  // Answered elsewhere, its own record unreadable, while the list is still being read again.
  checking: () => "Checking where this acknowledgement stands…",
};

// A pane only ever moves focus to its own status line, which carries this attribute. So focus landing on any pane's
// status line is never the person going somewhere (even when a background tab delivers the focusin late), and focus
// sitting on one is where a pane put it, not where the person put it.
const STATUS = "data-acknowledgement-status";

function refusalText(err) {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return "That didn't go through. Try again.";
}

export default function AcknowledgementPane({ doc, onDecided }) {
  const ack = doc.acknowledgement;
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [text, setText] = useState(null);
  const [refusing, setRefusing] = useState(false);
  const [reason, setReason] = useState("");
  const [answered, setAnswered] = useState(false);
  const [checking, setChecking] = useState(false);
  const [focusOn, setFocusOn] = useState(null);
  const statusLine = useRef(null);
  const pane = useRef(null);
  // Focus moves once, when this person's own answer lands, never again when a later reload changes the card.
  const focusOnAnswer = useRef(false);
  // Whether, while an answer was out, the person's last move (pointing, clicking, focusing or scrolling) was outside
  // this pane: then they have gone on, and the answer landing never pulls focus back to it. Coming back undoes it.
  const movedAway = useRef(false);
  const reasonBox = useRef(null);
  const refuseButton = useRef(null);
  // This person's own answer, once given here, says where it stands even before (or without) the list reloading. An
  // answer known only to have been given elsewhere gives way to the list's, once the list has it.
  const state = ANSWERED[text?.receipt?.decision]
    || (ack.state === "offered" && (checking ? "checking" : text?.receipt ? "elsewhere" : null)) || ack.state;
  const url = `/owner-portal/documents/${encodeURIComponent(doc.id)}/acknowledgement`;
  // FF-30-R004: a card listed from another of this person's barns names it; the server checks the membership.
  const scope = doc.barn_id ? { params: { barn_id: doc.barn_id } } : null;
  const regionId = `acknowledgement-${doc.id}`;
  // Focus is moved only if it was dropped (its button went) or sits on a status line a pane put it on: never out of the
  // text, the reason box or anything else the person is in.
  const dropped = () => {
    const here = document.activeElement;
    return !here || here === document.body || Boolean(here.hasAttribute?.(STATUS));
  };

  const toggle = async () => {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (text || loading) return;
    setLoading(true);
    setError(null);
    try {
      const { data } = await (scope ? api.get(url, scope) : api.get(url));
      setText(data);
    } catch (err) {
      setError(refusalText(err));
    } finally {
      setLoading(false);
    }
  };

  // The list read again. A failure there is said by the list itself; it never undoes the answer shown here.
  const reload = async () => {
    try {
      await onDecided?.();
    } catch {
      // nothing more to say here
    }
  };

  const respond = async decision => {
    if (busy) return;
    setBusy(true);
    setError(null);
    const body = { decision, version_id: text.version_id, sha256: text.sha256,
      ...(decision === "refuse" && reason.trim() ? { reason: reason.trim() } : {}) };
    try {
      const { data } = await (scope ? api.post(url, body, scope) : api.post(url, body));
      setText(current => ({ ...current, receipt: data.receipt }));
      setRefusing(false);
      focusOnAnswer.current = true;
      setAnswered(true);
      await reload();
    } catch (err) {
      setError(refusalText(err));
      // Answered elsewhere (another tab): reload, so where it stands is shown and the choice isn't offered again.
      if (err?.response?.data?.detail?.code === "acknowledgement_already_decided") {
        // Read its own record again for the answer given, so where it stands is shown, and focus lands there, at once.
        let own = null;
        try {
          const { data } = await (scope ? api.get(url, scope) : api.get(url));
          if (data?.receipt) own = data;
        } catch {
          // the list reload below may still say
        }
        if (own) {
          setText(own);
          focusOnAnswer.current = true;
          setAnswered(true);
          await reload();
        } else {
          // Not read: it says it is checking while the list is read again, then where the list says it stands, or, with
          // no answer read anywhere, that it was answered elsewhere (never still offered).
          setChecking(true);
          await reload();
          setChecking(false);
          setText(current => ({ ...current, receipt: current.receipt || { decision: "elsewhere" } }));
          focusOnAnswer.current = true;
          setAnswered(true);
        }
      }
    } finally {
      setBusy(false);
    }
  };

  // The buttons go once it is answered, so focus moves to the line saying where it now stands.
  useEffect(() => {
    if (answered && state !== "offered" && focusOnAnswer.current) {
      focusOnAnswer.current = false;
      if (!movedAway.current && dropped()) statusLine.current?.focus();
    }
  }, [answered, state]);
  // While it checks, its buttons are gone, so focus that went with them waits on the line saying it is checking.
  useEffect(() => {
    if (checking && !movedAway.current && dropped()) statusLine.current?.focus();
  }, [checking]);
  // While an answer is out, the person's last move (pointing, clicking, focusing or scrolling) decides whether they are
  // still here. A click counts too: any activation, by mouse, key or assistive technology, dispatches one, so the card
  // the person activated last is the one that keeps them.
  useEffect(() => {
    if (!busy) return undefined;
    movedAway.current = false;
    const moved = event => {
      const target = event.target;
      if (event.type === "focusin" && target?.hasAttribute?.(STATUS) && !pane.current?.contains(target)) return;
      movedAway.current = !pane.current?.contains(target);
    };
    const events = ["pointerdown", "click", "focusin", "wheel"];
    events.forEach(name => document.addEventListener(name, moved, { capture: true, passive: true }));
    return () => events.forEach(name => document.removeEventListener(name, moved, { capture: true }));
  }, [busy]);
  // Refuse opens the reason, and Cancel goes back: focus follows, so it isn't left on a button that went.
  useEffect(() => {
    if (focusOn === "reason") reasonBox.current?.focus();
    if (focusOn === "refuse") refuseButton.current?.focus();
  }, [focusOn, refusing]);

  // Nothing is offered while it checks where it stands: the server has already said it was answered.
  const undecided = text && !text.receipt && ack.state === "offered" && !checking;
  return (
    <div ref={pane} className="mt-4 space-y-2" data-testid={`acknowledgement-pane-${doc.id}`}>
      {WORDS[state] && (
        <p ref={statusLine} tabIndex={-1} role="status" data-acknowledgement-status="" className="text-[12.5px] text-equine-ink focus:outline-none">
          {WORDS[state](ack.version)}
        </p>
      )}
      <button type="button" onClick={toggle} aria-controls={regionId} aria-expanded={open}
        className="btn-secondary text-[12px] py-2 px-4 min-h-11">
        {open ? "Hide the acknowledgement" : "Read the acknowledgement"}
      </button>
      <div id={regionId} role="region" hidden={!open} aria-label={`Acknowledgement: ${doc.display_name || "Acknowledgement"}`}
        className="rounded-lg border border-equine-hairline bg-white/70 p-3 space-y-3">
        {loading && <div className="text-[13px] text-equine-ink">Loading the acknowledgement…</div>}
        {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
        {text && (
          <>
            <h3 className="font-medium text-equine-ink text-[14px]">Version {text.version}</h3>
            <div tabIndex={0} aria-label="Acknowledgement text"
              className="whitespace-pre-wrap break-words max-h-96 overflow-y-auto rounded-md border border-equine-hairline bg-white p-3 text-[13.5px] leading-relaxed text-equine-ink focus:outline-none focus-visible:ring-2 focus-visible:ring-equine-ink">
              {text.text}
            </div>
            <div className="text-[12px] text-equine-ink">
              Fingerprint (SHA-256): <span className="font-mono break-all">{text.sha256}</span>
            </div>
            {undecided && (
              <div className="space-y-2">
                <p className="text-[12.5px] text-equine-ink">
                  Accepting records that you read and accept this version. It isn't a legal signature.
                </p>
                {!refusing ? (
                  <div className="flex flex-wrap gap-2">
                    <button type="button" onClick={() => respond("accept")} disabled={busy}
                      className="btn-primary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">I accept this acknowledgement</button>
                    <button type="button" ref={refuseButton} onClick={() => { setRefusing(true); setFocusOn("reason"); }}
                      disabled={busy} className="btn-secondary text-[12px] py-2 px-4 min-h-11">Refuse</button>
                  </div>
                ) : (
                  <div className="space-y-2">
                    <label className="block text-[12.5px] text-equine-ink">
                      Why (optional)
                      <textarea ref={reasonBox} value={reason} onChange={event => setReason(event.target.value)} maxLength={500} rows={2}
                        className="mt-1 block w-full rounded-md border border-equine-hairline p-2 text-[13px] text-equine-ink" />
                    </label>
                    <div className="flex flex-wrap gap-2">
                      <button type="button" onClick={() => respond("refuse")} disabled={busy}
                        className="btn-primary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">Refuse this acknowledgement</button>
                      <button type="button" onClick={() => { setRefusing(false); setFocusOn("refuse"); }} disabled={busy}
                        className="btn-secondary text-[12px] py-2 px-4 min-h-11">Cancel</button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
