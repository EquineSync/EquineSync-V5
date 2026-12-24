import React, { useRef, useState } from "react";
import { api } from "../lib/api";

const DAY_MS = 24 * 60 * 60 * 1000;
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-cancel-${Date.now()}-${Math.random().toString(36).slice(2)}`;

const startOf = (lesson) => {
  const value = String(lesson.start_time || "");
  if (value.length <= 10) return null; // a date alone is not a time
  const start = new Date(value);
  return Number.isNaN(start.getTime()) ? null : start;
};

// The rule is shown before anyone confirms. A late cancel uses what the lesson would have used only where the server
// says so for this lesson (late_cancel_counts, FF-14-R007): only then do the words say so. They name a package credit
// only where one would be used too (late_cancel_credits).
export default function LessonCancel({ lesson, requestConfig, onChanged }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const attempt = useRef(null);
  const start = startOf(lesson);
  if (lesson.status !== "scheduled" || !start || start.getTime() <= Date.now()) return null;
  const late = start.getTime() - Date.now() < DAY_MS;
  const groupPolicy = lesson.group_cancel_policy;

  const cancel = async () => {
    attempt.current = attempt.current || newRequestId();
    setBusy(true); setProblem("");
    try {
      await api.post(`/my-lessons/${lesson.id}/cancel`, { request_id: attempt.current }, requestConfig);
      onChanged();
    } catch (error) {
      if (error?.response && error.response.status < 500) { // a refusal: this attempt is over, and a new try is a new request
        attempt.current = null;
        const detail = error.response.data?.detail;
        setProblem(detail?.message || (typeof detail === "string" ? detail : "This lesson couldn't be cancelled. Refresh and try again."));
      } else { // no clear answer: it may have landed, so the same id tries again
        setProblem("This may not have gone through. Try again.");
      }
      setBusy(false);
    }
  };

  const keep = () => {
    if (attempt.current) { onChanged(); return; } // an attempt may have landed, so the page reads what is true now
    setOpen(false); setProblem("");
  };

  if (!open) return <button type="button" className="btn-secondary mt-3" onClick={() => setOpen(true)}>Cancel lesson</button>;
  return <div className="mt-3" role="group" aria-label="Cancel this lesson">
    {groupPolicy === "waitlist" ? (
      <p>You were booked from the waitlist. You can cancel up to two hours before the lesson without a late mark. After that, a cancellation is late only if your rider is the last one booked.</p>
    ) : groupPolicy === "direct" ? (
      <p>Within 24 hours of this group lesson, a cancellation is late only if your rider is the last one booked when you cancel.</p>
    ) : <p>Cancelling less than 24 hours before a lesson counts as a late cancel, and the trainer is told.</p>}
    {!groupPolicy && lesson.late_cancel_counts === true && <p data-testid="lesson-cancel-uses">If this lesson would use a lesson from your agreement{lesson.late_cancel_credits === true ? " or a package credit" : ""}, a late cancel uses it too. Your trainer can give it back.</p>}
    {!groupPolicy && late && <p className="font-medium" data-testid="lesson-cancel-late">This lesson starts in less than 24 hours, so cancelling it now is a late cancel.</p>}
    <p className="text-sm text-equine-inkMuted">This cancels this lesson only.</p>
    {problem && <p role="alert">{problem}</p>}
    <div className="mt-2 flex flex-wrap gap-2">
      <button type="button" className="btn-secondary" disabled={busy} onClick={cancel}>{busy ? "Cancelling…" : "Cancel this lesson"}</button>
      <button type="button" className="btn-secondary" disabled={busy} onClick={keep}>Keep this lesson</button>
    </div>
  </div>;
}
