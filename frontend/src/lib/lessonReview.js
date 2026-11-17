import { useEffect, useState } from "react";
import { api } from "./api";

// FF-15-R005 and R006 screens (lead, 16 Nov 2026): shown only while the API offers them
// (TRAINING_FEATURES names lessons and lesson_review_screens, and the viewer is barn staff).
export function useLessonReviewScreens() {
  const [offered, setOffered] = useState(false);
  useEffect(() => {
    let live = true;
    api.get("/lesson-review-screens")
      .then((r) => { if (live) setOffered(r.data?.enabled === true); })
      .catch(() => { if (live) setOffered(false); });
    return () => { live = false; };
  }, []);
  return offered;
}

// The attendance values POST /lessons/{id}/actuals accepts, in words.
export const ATTENDANCE = [
  ["attended", "Attended"],
  ["no_show", "No-show"],
  ["late_cancel", "Late cancellation"],
  ["not_recorded", "Not recorded"],
];
export const attendanceLabel = (value) => (ATTENDANCE.find(([v]) => v === value) || [null, "Not recorded"])[1];

// How a horse figures in a session (GET /horses/{id}/lesson-impact horse_role).
export const HORSE_ROLE = {
  planned: "planned horse",
  substitute: "substitute horse",
  replaced_by_substitute: "planned, but another horse substitutes",
};

// A request id the actuals route accepts (6 to 128 letters, digits, '-' or '_'); one per form, so a resend replays.
export const newRequestId = () => (globalThis.crypto?.randomUUID?.() || `la-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`);

// The API's refusal in words: a plain detail, or {code, message}.
export const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return fallback;
};
