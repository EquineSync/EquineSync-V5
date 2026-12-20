// #1588: a page shows the emergency vet Authorization Record only after the person has agreed to its disclaimer: the
// full text the first time, the short notice every 30 days, the full text again after 180 days (the server decides,
// backend/core/vet_authorization_disclaimer.py). While a text is due nothing opens by itself, so the rest of the page
// stays in use (the owner's card, an incident): the record's place shows that it is hidden, with a button that opens a
// pop-up with every word of the text. The box must be ticked before Agree, which records the agreement and closes it
// (or shows the next text, if another is still due); Close keeps the record hidden and the rest of the page in use.
// With `auto` on, which no page sets now, the same pop-up opens over the page by itself and can't be dismissed: the
// other way out is to leave the page, and the record stays hidden until the person agrees.
// The status is read each time a page with the record opens. A read that fails, or a reply that can't be read, keeps
// the record hidden and says so, with a way to try again.
import React, { useCallback, useEffect, useState } from "react";
import { AlertDialog, AlertDialogContent, AlertDialogDescription, AlertDialogTitle } from "./ui/alert-dialog";
import { agreeToDisclaimer, readDisclaimer, textChanged } from "../lib/vetDisclaimer";

export const DISCLAIMER_TITLE = "Authorization Record Disclaimer";
export const DISCLAIMER_BOX = "I understand and agree to this disclaimer.";
export const DISCLAIMER_HIDDEN = "Agree to the disclaimer to see this Authorization Record.";
export const DISCLAIMER_UNLOADED = "The disclaimer for this Authorization Record could not be loaded, so the record is hidden. Check your connection and try again.";
export const DISCLAIMER_CHANGED = "The disclaimer has changed. Please read it again and agree.";
export const DISCLAIMER_NOT_SAVED = "Your agreement could not be recorded. Check your connection and try again.";

// Back to where the person came from; a page with nothing before it in this tab goes to the start page instead.
// React Router keeps the tab's place in its history in history.state.idx; history.length can't say, as it counts the
// pages after this one too (a page opened on its own, left, then come back to with the browser's Back).
export const leavePage = () => {
  const idx = window.history.state?.idx;
  if (typeof idx === "number" && idx > 0) window.history.back();
  else window.location.assign("/");
};

export const DISCLAIMER_OPEN = "Read and Agree";

export default function VetDisclaimerGate({ children, frame = (inner) => inner, onLeave = leavePage, auto = false, testid = "vet-disclaimer" }) {
  const [shown, setShown] = useState(null);       // the server's answer: { due, version, paragraphs, text_sha256 }
  const [opened, setOpened] = useState(false);    // with `auto` off: the person opened the pop-up
  const [failed, setFailed] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [ticked, setTicked] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(() => readDisclaimer()
    .then((status) => { setShown(status); setFailed(false); setTicked(false); })
    .catch(() => { setShown(null); setFailed(true); }), []);
  useEffect(() => { load(); }, [load]);

  if (shown && shown.due === null) return children;
  if (failed) return frame(
    <div data-testid={`${testid}-unloaded`}>
      <p role="alert" className="text-[15px] text-equine-clay">{DISCLAIMER_UNLOADED}</p>
      <button type="button" disabled={retrying} onClick={async () => { setRetrying(true); try { await load(); } finally { setRetrying(false); } }}
        className="btn-secondary text-sm !py-2 !px-3 mt-3 min-h-[44px] disabled:opacity-50" data-testid={`${testid}-retry`}>
        {retrying ? "Trying Again…" : "Try Again"}
      </button>
    </div>,
  );
  if (!shown) return null;

  const agree = async () => {
    if (!ticked || sending) return;
    setSending(true);
    setError("");
    try {
      const next = await agreeToDisclaimer(shown);
      setTicked(false);               // another text still due is a new agreement, with its own box
      setShown(next);
    } catch (err) {
      if (textChanged(err)) { setError(DISCLAIMER_CHANGED); await load(); }
      else setError(DISCLAIMER_NOT_SAVED);
    } finally {
      setSending(false);
    }
  };

  return (
    <>
      {frame(
        <div>
          <p className="text-[15px] text-equine-inkMuted" data-testid={`${testid}-hidden`}>{DISCLAIMER_HIDDEN}</p>
          {!auto && (
            <button type="button" onClick={() => { setError(""); setOpened(true); }}
              className="btn-secondary text-sm !py-2 !px-3 mt-2 min-h-[44px]" data-testid={`${testid}-open`}>{DISCLAIMER_OPEN}</button>
          )}
        </div>,
      )}
      {(auto || opened) && (
      <AlertDialog open onOpenChange={() => {}}>
        <AlertDialogContent onEscapeKeyDown={(e) => e.preventDefault()} data-testid={testid} data-due={shown.due}
          className="bg-equine-black border border-equine-hairline text-equine-ivory max-w-2xl max-h-[90vh] flex flex-col rounded-xl">
          <AlertDialogTitle className="font-display text-2xl text-equine-ivory">{DISCLAIMER_TITLE}</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="overflow-y-auto space-y-3 text-[15px] leading-relaxed text-equine-ivory pr-1" data-testid={`${testid}-text`}>
              {shown.paragraphs.map((paragraph, i) => <p key={i}>{paragraph}</p>)}
            </div>
          </AlertDialogDescription>
          <label className="flex items-start gap-3 text-[15px] text-equine-ivory cursor-pointer">
            <input type="checkbox" checked={ticked} disabled={sending} onChange={(e) => setTicked(e.target.checked)}
              className="mt-1" data-testid={`${testid}-box`} />
            <span>{DISCLAIMER_BOX}</span>
          </label>
          {error && <p role="alert" className="text-[14px] text-equine-clay" data-testid={`${testid}-error`}>{error}</p>}
          <div className="flex flex-col-reverse sm:flex-row sm:justify-end gap-2">
            {auto
              ? <button type="button" onClick={onLeave} className="btn-secondary" data-testid={`${testid}-leave`}>Leave This Page</button>
              : <button type="button" onClick={() => { setOpened(false); setTicked(false); }} className="btn-secondary"
                  data-testid={`${testid}-close`}>Close</button>}
            <button type="button" onClick={agree} disabled={!ticked || sending} className="btn-primary disabled:opacity-50"
              data-testid={`${testid}-agree`}>{sending ? "Saving…" : "Agree"}</button>
          </div>
        </AlertDialogContent>
      </AlertDialog>
      )}
    </>
  );
}
