// FF-28-R001 Unread, section 2 of #1701 comment 7667143793: "Mark all as read" for the reader's own Unread. The server
// keeps one time per reader and barn (POST /messages/unread/mark-all-read): a message whose current wording was sent at
// or before it leaves Unread, and a correction made after it is unread again. Nothing is opened and no message changes.
import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

export const MARKED = "Everything sent to you so far is marked as read.";
export const NOT_MARKED = "Messages couldn't be marked as read. Try again.";
export const UNAVAILABLE = "Unread messages aren't available now. Open All messages from the menu.";

// `show`: whether the list has something to mark; the button is drawn only then, and what was said stays either way.
// `onMarked` reads the list again once the mark is kept. `focusAfter`: where focus goes if the button had it and is
// then taken away (the list emptied).
export default function MarkAllRead({ request, show, onMarked, focusAfter }) {
  const [state, setState] = useState("idle");
  const busy = useRef(false), focused = useRef(false), live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  useEffect(() => {
    if (!show && focused.current) { focused.current = false; focusAfter?.current?.focus(); }
  }, [show, focusAfter]);
  const mark = async () => {
    if (busy.current) return;
    busy.current = true;
    setState("busy");
    try {
      await api.post("/messages/unread/mark-all-read", {}, request);
      if (!live.current) return;
      setState("marked");
      onMarked?.();
    } catch (err) {
      if (live.current) setState(err?.response?.status === 404 ? "unavailable" : "failed");
    } finally {
      busy.current = false;
    }
  };
  return (
    <div className="mb-3 space-y-2">
      {/* aria-disabled, not disabled, while it is being kept: a disabled button would drop keyboard focus. */}
      {show && (
        <button type="button" onClick={mark} aria-disabled={state === "busy" ? "true" : undefined}
          onFocus={() => { focused.current = true; }} onBlur={() => { focused.current = false; }}
          className="btn-secondary min-h-[44px] text-[12px] !py-1.5 !px-3 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed">
          {state === "busy" ? "Marking as read…" : "Mark all as read"}
        </button>
      )}
      <p role="status" className="text-[13px] text-equine-ink empty:hidden">{state === "marked" ? MARKED : ""}</p>
      {(state === "failed" || state === "unavailable") && (
        <p role="alert" className="text-[13px] text-equine-ink">{state === "failed" ? NOT_MARKED : UNAVAILABLE}</p>
      )}
    </div>
  );
}
