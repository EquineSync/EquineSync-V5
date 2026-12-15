import React, { useEffect, useState } from "react";
import { LINK_TYPES, MAX_LINKS, linkLabel } from "./disputeWords";
import useFocusMoves from "./useFocusMoves";

export const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-white px-3 py-2 text-[13px] text-equine-ink";

export const AMOUNT = /^\d+(?:\.\d{1,2})?$/;

// What Accept and Confirm name: the proposal, correction or remedy record this reader is shown, by its own time. The server
// refuses the step 409 when what is pending is another (core/dispute_cases _named), before anything is written.
export const named = (key, at) => (at ? { [key]: at } : undefined);

export function Block({ title, children, testid }) {
  return (
    <div className="mt-3" data-testid={testid}>
      <div className="label-eyebrow-muted mb-1">{title}</div>
      {children}
    </div>
  );
}

export function Links({ links }) {
  if (!Array.isArray(links) || !links.length) return null;
  return (
    <ul className="text-[12.5px] text-equine-inkMuted space-y-0.5">
      {links.map((link) => (
        <li key={`${link.type}:${link.id}`} className="break-words">
          {linkLabel(link.type)}: {link.id} {link.verified ? "(verified)" : "(stated by a party, not verified)"}
        </li>
      ))}
    </ul>
  );
}

// Opens the form named `opens`. data-opens: Cancel puts focus back on it (DisputeCaseView).
export const Opener = ({ label, opens, setForm, busy, testid }) => (
  <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => setForm(opens)} data-opens={opens} data-testid={testid}>{label}</button>
);

// Links a party asserts ({type, id}); the server keeps them as not verified.
// Rows with a blank id are left out of what is sent.
export const cleanLinks = (rows) => rows
  .map((row) => ({ type: row.type, id: String(row.id || "").trim().slice(0, 120) }))
  .filter((row) => row.type && row.id);

export function LinksEditor({ value, onChange, disabled, testid }) {
  const set = (index, patch) => onChange(value.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  return (
    <div className="grid gap-2" data-testid={testid}>
      {value.map((row, index) => (
        <div key={index} className="flex gap-2 items-center">
          <select className={`${FIELD} !w-48`} value={row.type} disabled={disabled} aria-label="Kind of record"
            onChange={(event) => set(index, { type: event.target.value })} data-testid={`${testid}-type-${index}`}>
            {LINK_TYPES.map(([type, label]) => <option key={type} value={type}>{label}</option>)}
          </select>
          <input className={FIELD} value={row.id} maxLength={120} disabled={disabled} aria-label="Record reference"
            onChange={(event) => set(index, { id: event.target.value })} data-testid={`${testid}-id-${index}`} />
          <button type="button" className="text-[12px] underline text-equine-inkMuted" disabled={disabled}
            onClick={() => onChange(value.filter((_, i) => i !== index))}>Remove</button>
        </div>
      ))}
      {value.length < MAX_LINKS && (
        <button type="button" className="text-[12px] underline text-equine-inkMuted justify-self-start" disabled={disabled}
          onClick={() => onChange([...value, { type: LINK_TYPES[0][0], id: "" }])} data-testid={`${testid}-add`}>
          Link a record
        </button>
      )}
    </div>
  );
}

// One text box and one button, for the steps whose body is {text}. held: nothing on this case may be sent until it
// has been read again (DisputeCaseView); the text and Cancel stay available. onTyped: told whether anything is typed,
// so a read that closes the form can say what went with it. optional: it may be sent blank.
export function TextStep({ label, hint, maxLength, button, busy, held = false, optional = false, onSubmit, onCancel, onTyped, testid }) {
  const [text, setText] = useState("");
  const typed = text.trim().length > 0;
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const ready = (optional || typed) && !busy && !held;
  return (
    <form className="grid gap-2 mt-2" data-testid={testid}
      onSubmit={(event) => { event.preventDefault(); if (ready) onSubmit(text.trim()); }}>
      <label className="text-[12.5px] text-equine-inkMuted">{label}
        <textarea className={FIELD} rows={3} maxLength={maxLength} value={text} disabled={busy}
          onChange={(event) => setText(event.target.value)} data-testid={`${testid}-text`} />
      </label>
      {hint && <p className="text-[12.5px] text-equine-inkMuted">{hint}</p>}
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : button}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

// A step that closes or commits the case asks once more before it is sent. held: as for TextStep.
// version: the case's version as shown. A step left asking once more goes back to its button once the case shown is
// at a higher version (a read, or another step's answer), as an open form closes (DisputeCaseView), so it is asked
// again about the case as it now stands. A case on screen never goes back to a lower version (useDisputes.newerThan).
// Asking puts focus on the question, not on its answer: a key held down on the first button must not press the second.
export function ConfirmStep({ label, question, confirm, busy, held = false, onConfirm, testid, primary = false, version }) {
  const [askedAt, setAskedAt] = useState(null);
  const asking = askedAt !== null && askedAt >= version;
  const { root, move } = useFocusMoves();   // root: the button, or the question in its place
  // "Not now" on a case that is held: the button is off, so focus goes to the case's notice, which says why.
  const ask = (at) => {
    move((shown) => (shown.matches(":disabled") ? shown.closest("[data-case]")?.querySelector("[role='status']") : shown));
    setAskedAt(at);
  };
  if (!asking) {
    return (
      <button ref={root} type="button" className={primary ? "btn-primary text-[12px]" : "btn-secondary text-[12px]"} disabled={busy || held}
        onClick={() => ask(version)} data-testid={testid}>{label}</button>
    );
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-2" data-testid={`${testid}-ask`}>
      <span ref={root} tabIndex={-1} className="text-[12.5px] text-equine-ink">{question}</span>
      <button type="button" className="btn-primary text-[12px]" disabled={busy || held}
        onClick={async () => { await onConfirm(); setAskedAt(null); }} data-testid={`${testid}-confirm`}>
        {busy ? "Sending..." : confirm}
      </button>
      <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={() => ask(null)}>Not now</button>
    </span>
  );
}
