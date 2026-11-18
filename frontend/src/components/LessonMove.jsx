/**
 * LessonMove — FF-15-R008 A2a, "Ask to move it" on My lessons (lead, 17 Nov 2026; behind TRAINING_FEATURES=lesson_series_scope).
 * A family asks to move one lesson to one of its trainer's open times for its rider (GET /my-lessons/{id}/replacements,
 * then a lesson request of kind "reschedule"). The lesson stays booked until the trainer confirms. Asking isn't a
 * cancellation, so it's never a late cancel (lead Q3, a default the founder may change). The words say nothing about
 * credits (lead, 7 Nov).
 */
import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { barnTime } from "../lib/barnTime";

const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-move-${Date.now()}-${Math.random().toString(36).slice(2)}`;

const startOf = (lesson) => {
  const value = String(lesson.start_time || "");
  if (value.length <= 10) return null; // a date alone is not a time
  const start = new Date(value);
  return Number.isNaN(start.getTime()) ? null : start;
};

export default function LessonMove({ lesson, riderId, zone, requestConfig, onChanged }) {
  const [times, setTimes] = useState(null); // null: closed; "loading"; "failed"; {refused: words}; or the open times
  const [chosen, setChosen] = useState(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [sent, setSent] = useState(false);
  const attempt = useRef(null);
  // Only the newest read may fill the picker, and none once it closes (CodeRabbit, 17 Nov): a late reply would reopen
  // it, or put an older list under the chosen index.
  const reads = useRef(0);
  // "Sent" stands only until the page shows the waiting move; once that move ends (declined, withdrawn), the lesson
  // offers a move again (CodeRabbit, 17 Nov).
  const waitingNow = Boolean(lesson.move_waiting);
  useEffect(() => {
    if (!waitingNow) return;
    // The move is now the page's to show: this dialog starts afresh if it ends.
    setSent(false); setTimes(null); setChosen(null); setProblem("");
    attempt.current = null;
    reads.current += 1;  // a read still in flight is set aside
  }, [waitingNow]);
  const start = startOf(lesson);
  if (lesson.status !== "scheduled" || !start || start.getTime() <= Date.now()) return null;
  // A move already waiting is named, not offered again (lead's reviewer, 17 Nov): the server keeps one per lesson.
  if (lesson.move_waiting) {
    const waiting = lesson.move_waiting;
    return <p className="mt-3 text-sm" data-testid={`lesson-move-waiting-${lesson.id}`}>
      A move to {barnTime(waiting.start_time, zone)} is waiting for {waiting.trainer_name || "your trainer"}. Your lesson stays booked
      until they confirm it.</p>;
  }

  const read = async () => {
    const mine = ++reads.current;
    setTimes("loading"); setChosen(null);
    try {
      const { data } = await api.get(`/my-lessons/${lesson.id}/replacements`, requestConfig);
      if (mine === reads.current) setTimes(Array.isArray(data?.replacements) ? data.replacements : "failed");
    } catch (error) {
      if (mine !== reads.current) return;
      const detail = error?.response?.status < 500 ? error.response.data?.detail : null;
      // A refusal says why (this lesson can't move now); trying again wouldn't change that (lead's reviewer, 17 Nov).
      setTimes(detail ? { refused: detail.message || (typeof detail === "string" ? detail : "This lesson can't be moved now.") } : "failed");
    }
  };

  const send = async () => {
    const time = times[chosen];
    attempt.current = attempt.current || newRequestId();
    setBusy(true); setProblem("");
    try {
      await api.post("/my-lessons/booking-requests", {
        request_id: attempt.current, kind: "reschedule", lesson_id: lesson.id, opening_id: time.opening_id, date: time.date, rider_id: riderId,
      }, requestConfig);
      setSent(true);  // said at once; the page then reads the lessons again and shows the waiting move
      setBusy(false);  // so a later move, once this one ends, isn't left disabled (CodeRabbit, 17 Nov)
      onChanged();
    } catch (error) {
      if (error?.response && error.response.status < 500) { // a refusal: this attempt is over, and a new try is a new request
        attempt.current = null;
        const detail = error.response.data?.detail;
        setProblem(detail?.code === "already_requested" ? "A request to move this lesson is already waiting for your trainer."
          : detail?.message || (typeof detail === "string" ? detail : "This request couldn't be sent. Refresh and try again."));
      } else { // no clear answer: it may have landed, so the same id tries again
        setProblem("This may not have gone through. Try again.");
      }
      setBusy(false);
    }
  };

  const keep = () => {
    if (attempt.current) { onChanged(); return; } // an attempt may have landed, so the page reads what is true now
    reads.current += 1; // a read still in flight is set aside
    setTimes(null); setChosen(null); setProblem("");
  };

  if (sent) return <p className="mt-3 text-sm" role="status">Sent to your trainer. Your lesson stays booked until they confirm the new time.</p>;
  if (times === null) return <button type="button" className="btn-secondary mt-3 ml-2" onClick={read}>Ask to move it</button>;
  // A time from an opening of another length changes the lesson's length: said beside it (lead's reviewer, 17 Nov).
  const length = (time) => `${time.duration_min} minutes${lesson.duration_min && time.duration_min !== lesson.duration_min
    ? ` (your lesson is ${lesson.duration_min} now)` : ""}`;
  return <div className="mt-3" role="group" aria-label="Ask to move this lesson">
    <p>Your lesson stays booked until your trainer confirms the new time. If they decline, it stays as it is.</p>
    <p>Asking to move isn't a cancellation, so it's never a late cancel.</p>
    <p className="text-sm text-equine-inkMuted">This moves this lesson only.</p>
    {times === "loading" ? <p role="status">Loading your trainer's open times…</p>
      : times === "failed" ? <p role="alert">Open times couldn't be loaded. <button type="button" className="underline" onClick={read}>Try again</button></p>
        : times.refused ? <p role="alert">{times.refused}</p>
        : times.length === 0 ? <p>Your trainer has no open times for this rider coming up. Ask your trainer about another time.</p>
          : <fieldset className="mt-2 border-0 p-0" disabled={busy}>
            <legend className="font-medium">Choose a new time</legend>
            {times.map((time, index) => <label key={`${time.opening_id}-${time.date}`} className="flex items-center gap-2 mt-1">
              <input type="radio" name={`move-${lesson.id}`} checked={chosen === index} onChange={() => {
                // Another time is another request: an unanswered attempt's id stays with the time it was sent for. If
                // that one landed, the server holds one waiting move per lesson and says so.
                if (index !== chosen) attempt.current = null;
                setChosen(index);
              }} />
              <span>{barnTime(time.start_time, zone)} · {length(time)}{time.trainer_name ? ` with ${time.trainer_name}` : ""}</span>
            </label>)}
          </fieldset>}
    {problem && <p role="alert">{problem}</p>}
    <div className="mt-2 flex flex-wrap gap-2">
      {Array.isArray(times) && times.length > 0 && <button type="button" className="btn-secondary" disabled={busy || chosen === null} onClick={send}>
        {busy ? "Sending…" : "Send the request"}</button>}
      <button type="button" className="btn-secondary" disabled={busy} onClick={keep}>Keep it as it is</button>
    </div>
  </div>;
}
