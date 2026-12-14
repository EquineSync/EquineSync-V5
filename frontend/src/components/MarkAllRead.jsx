// FF-28-R001 Unread, section 2 of #1701 comment 7667143793: "Mark all as read" for the reader's own Unread. The server
// keeps one time per reader and barn (POST /messages/unread/mark-all-read): when the list on screen was read (`asOf`, as
// that list said it), so a message that lands after it stays unread. A message whose current wording was sent at or
// before that time leaves Unread, and a correction made after it is unread again. Nothing is opened, no message changes.
import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

// What the mark covers (the lead, #1978 comment 7689191370): what Unread held when this list was loaded. A message that
// arrived after that stays unread, and the list read again below shows it.
export const MARKED = "Everything in Unread when this list was loaded is now marked as read.";
export const NOT_MARKED = "Messages couldn't be marked as read. Try again.";
export const UNAVAILABLE = "Unread messages aren't available now. Open All messages from the menu.";
export const NOT_HERE = "Messages can't be marked as read from this account here.";

// `show`: whether the list has something to mark; the button is drawn only then (and only with `asOf`, when that list was
// read), and what was said stays either way. `onMarked` reads the list again once the mark is kept. `focusAfter`: where
// focus goes if the button had it and is then taken away (the list emptied).
// `settled`: the list has read successfully (a reload that briefly empties it, or a read that fails, never takes a
// standing failure away).
export default function MarkAllRead({ request, show, asOf, onMarked, focusAfter, settled = true }) {
  const offered = Boolean(show && asOf);
  const [state, setState] = useState("idle");
  const busy = useRef(false), focused = useRef(false), live = useRef(true);
  // What the page shows now, read when an answer lands (review 4): a failure with nothing left to mark says nothing.
  const nothingToMark = useRef(false);
  nothingToMark.current = !offered && settled;
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  useEffect(() => {
    if (!offered && focused.current) { focused.current = false; focusAfter?.current?.focus(); }
  }, [offered, focusAfter]);
  // A failure said earlier goes with the button: with nothing to mark there is nothing to try again (review 2).
  useEffect(() => {
    if (!offered && settled) setState(current => (["failed", "unavailable", "not_here"].includes(current) ? "idle" : current));
  }, [offered, settled]);
  const mark = async () => {
    if (busy.current) return;
    busy.current = true;
    setState("busy");
    try {
      await api.post("/messages/unread/mark-all-read", { as_of: asOf }, request);
      if (!live.current) return;
      setState("marked");
      onMarked?.();
    } catch (err) {
      const status = err?.response?.status;
      if (!live.current) return;
      // Refused on its way back (another session or barn took over, lib/api): whether it was kept isn't known, so
      // nothing is said of it; the page asks for the session to be confirmed (review 6).
      if (err?.refusedOnReturn || nothingToMark.current) setState("idle");
      else setState(status === 404 ? "unavailable" : [403, 409].includes(status) ? "not_here" : "failed");
    } finally {
      busy.current = false;
    }
  };
  return (
    <div className="mb-3">
      {/* aria-disabled, not disabled, while it is being kept: a disabled button would drop keyboard focus. */}
      {offered && (
        <button type="button" onClick={mark} aria-disabled={state === "busy" ? "true" : undefined}
          onFocus={() => { focused.current = true; }} onBlur={() => { focused.current = false; }}
          className="btn-secondary min-h-[44px] text-[12px] !py-1.5 !px-3 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed">
          {state === "busy" ? "Marking as read…" : "Mark all as read"}
        </button>
      )}
      {/* Always on the page, so what is written into it is announced. */}
      <p role="status" className="text-[13px] text-equine-ink mt-2 empty:mt-0">{state === "marked" ? MARKED : ""}</p>
      {["failed", "unavailable", "not_here"].includes(state) && (
        <p role="alert" className="text-[13px] text-equine-ink mt-2">
          {{ failed: NOT_MARKED, unavailable: UNAVAILABLE, not_here: NOT_HERE }[state]}
        </p>
      )}
    </div>
  );
}
