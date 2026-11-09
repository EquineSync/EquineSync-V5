import React, { useEffect, useRef } from "react";
import { DOCUMENT_REMOVAL_NOTICE } from "../lib/documentRemoval";

// Asks before a document is removed and says what removing really does (FF-31-R008).
// `verb` is the action's own label ("Remove" or "Archive"), so the confirm button matches the button that opened it.
// Focus: the question takes focus when it opens; "Keep it" gives focus back to the button that opened it. After a
// removal that row is gone, so the caller moves focus (see `onConfirm`). Key this panel by the document's id so
// opening it for another document moves focus to the new question.
export default function DocumentRemovalConfirm({ name, verb = "Remove", busy = false, onConfirm, onCancel, testid }) {
  const heading = useRef(null);
  const opener = useRef(null);
  const wasBusy = useRef(false);
  useEffect(() => {
    opener.current = document.activeElement;
    heading.current?.focus();
  }, []);
  // A refused removal leaves the question open, but disabling the focused button dropped focus to the page:
  // when the request ends with the question still here, focus returns to it.
  useEffect(() => {
    if (wasBusy.current && !busy) heading.current?.focus();
    wasBusy.current = busy;
  }, [busy]);
  const cancel = () => {
    const back = opener.current;
    onCancel();
    if (back && back.isConnected && typeof back.focus === "function") back.focus();
  };
  return (
    <div role="group" aria-labelledby={`${testid}-title`} className="mt-3 rounded-lg border border-equine-hairline bg-equine-soft/55 px-4 py-3" data-testid={testid}>
      <p id={`${testid}-title`} ref={heading} tabIndex={-1} className="text-equine-ink text-[14px]">
        {verb} {name ? `“${name}”` : "this document"}?
      </p>
      {DOCUMENT_REMOVAL_NOTICE.map((line) => (
        <p key={line} className="text-equine-inkMuted text-[12.5px] mt-1">{line}</p>
      ))}
      <div className="flex gap-2 mt-3">
        <button type="button" disabled={busy} onClick={onConfirm} className="btn-primary text-[12px] disabled:opacity-40" data-testid={`${testid}-confirm`}>{verb}</button>
        <button type="button" disabled={busy} onClick={cancel} className="btn-secondary text-[12px]" data-testid={`${testid}-cancel`}>Keep it</button>
      </div>
    </div>
  );
}
