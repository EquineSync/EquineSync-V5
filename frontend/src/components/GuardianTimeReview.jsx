import React, { useRef, useState } from "react";
import { api } from "../lib/api";
import { barnTime } from "../lib/barnTime";

export default function GuardianTimeReview({ review, zone, capture, requestConfig, onChanged }) {
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function approve() {
    const current = capture();
    if (!current() || sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      await api.post(`/lessons/${encodeURIComponent(review.lesson_id)}/guardian-time-review`,
        { version: review.version, start_time: review.start_time, confirm: true }, requestConfig);
      if (current()) onChanged();
    } catch {
      if (current()) setError(true);
    } finally {
      sending.current = false;
      if (current()) setBusy(false);
    }
  }
  return <section aria-label="Guardian review of lesson time">
    <p>{review.state === "approved" ? "Approved lesson time" : "Proposed lesson time"} · {barnTime(review.start_time, zone)}</p>
    {review.state === "pending" && <button type="button" className="btn-secondary" disabled={busy || error}
      onClick={approve}>Approve this lesson time</button>}
    {error && <p role="alert">Approval could not be confirmed. Refresh lessons to see the current time and decision.</p>}
  </section>;
}
