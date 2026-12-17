import { useEffect, useState } from "react";
import { api } from "./api";
import { barnTime, LESSON_TIME } from "./barnTime";

const ZONED = /(Z|[+-]\d{2}:?\d{2})$/i;
// Date, time to the minute, then optional seconds and fraction; the lesson API accepts either separator.
const NAIVE = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?/;

// A no-zone time's digits as if UTC (ms), seconds and milliseconds kept (CodeRabbit, 17 Nov 2026).
const wallUtc = (parts) => {
  const [y, mo, d, h, mi, s] = parts.slice(1, 7).map((v) => Number(v || 0));
  const ms = parts[7] ? Number(parts[7].slice(0, 3).padEnd(3, "0")) : 0;
  return Date.UTC(y, mo - 1, d, h, mi, s, ms);
};

// The widest gap between any barn's clock and UTC (UTC+14, Kiribati).
const WIDEST_ZONE_GAP_MS = 14 * 3600 * 1000;

// When a lesson may have started anywhere (ms), or null when its time can't be read (CodeRabbit, 17 Nov 2026).
// A time with its zone is exact. A stored time with no zone is the barn's wall clock: its digits are read as they
// are, never on this viewer's clock, and the earliest any barn could reach them (UTC+14) is when it may have begun.
export function eligibleAt(value) {
  const raw = typeof value === "string" ? value.trim() : "";
  if (ZONED.test(raw)) {
    const at = new Date(raw).getTime();
    return Number.isNaN(at) ? null : at;
  }
  const parts = NAIVE.exec(raw);
  if (!parts) return null;
  return wallUtc(parts) - WIDEST_ZONE_GAP_MS;
}

// The widest gap west of UTC any barn's clock has (UTC-12).
const WIDEST_WEST_GAP_MS = 12 * 3600 * 1000;

// Digits past the millisecond, which a Date and wallUtc drop (the API stores microseconds).
const PAST_MS = /:\d{2}:\d{2}\.\d{3}(\d+)/;
// 1 when a time has a non-zero digit past the millisecond: a boundary that must never be early is rounded up past it.
const roundUpMs = (raw) => (/[1-9]/.test(PAST_MS.exec(raw)?.[1] || "") ? 1 : 0);

// When a lesson has surely begun everywhere (ms), or null when its time can't be read (CodeRabbit, 17 Nov 2026).
// A time with its zone is exact; one with none has surely begun only once its digits have passed at a UTC-12 barn.
// Either way it is rounded up to the next millisecond when its time is finer than that (CodeRabbit, 17 Nov).
export function latestStartAt(value) {
  const raw = typeof value === "string" ? value.trim() : "";
  const at = eligibleAt(raw);
  if (at === null) return null;
  const gap = ZONED.test(raw) ? 0 : WIDEST_ZONE_GAP_MS + WIDEST_WEST_GAP_MS;
  return at + gap + roundUpMs(raw);
}

// A lesson time on the barn's clock (CodeRabbit, 17 Nov 2026). A stored time with no zone is already the barn's wall
// clock (the API reads it so): show its own digits named with the barn's zone, never re-read on the viewer's clock.
export function lessonTime(value, zone) {
  const raw = typeof value === "string" ? value.trim() : "";
  const parts = NAIVE.exec(raw);
  if (!parts || ZONED.test(raw)) return barnTime(value, zone);
  const wall = new Date(wallUtc(parts));
  const text = wall.toLocaleString([], { ...LESSON_TIME, timeZone: "UTC" });
  if (!zone) return text;
  for (const timeZoneName of ["shortGeneric", "short"]) {
    try {
      const name = new Intl.DateTimeFormat([], { timeZone: zone, timeZoneName }).formatToParts(wall)
        .find((part) => part.type === "timeZoneName")?.value;
      if (name) return `${text} ${name}`;
    } catch {
      // try the next name
    }
  }
  return text;
}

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
