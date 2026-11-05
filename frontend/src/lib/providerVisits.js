import { fmtDateTime } from "./api";

// Words for the shapes core/provider_visits.py and core/provider_visit_requests.py return.
export const CATEGORY_LABEL = { vet: "Veterinary", farrier: "Farrier", body_worker: "Bodywork", rehab: "Rehab", other: "Other" };
export const OUTCOME_LABEL = { completed: "Completed", partial: "Partly done", deferred: "Deferred", not_seen: "Not seen" };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// The server's words for a refusal; never a transport message.
export const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return typeof detail?.message === "string" ? detail.message : fallback;
};

// A day-only visit has no time, so it never goes through a Date: as an instant it would read as the day
// before anywhere west of UTC.
export const dayLabel = (day) => {
  const [, year, month, date] = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day)) || [];
  return MONTHS[Number(month) - 1] ? `${MONTHS[Number(month) - 1]} ${Number(date)}, ${year}` : String(day);
};

export const timingLabel = (timing) => {
  if (timing?.mode === "exact") return fmtDateTime(timing.at);
  if (timing?.mode === "window") return `${fmtDateTime(timing.window_start)} to ${fmtDateTime(timing.window_end)}`;
  if (timing?.mode === "day") return dayLabel(timing.day);
  return "No time set";
};

const localDay = (at) => {
  const day = new Date(at);
  return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, "0"), String(day.getDate()).padStart(2, "0")].join("-");
};

// Whether a time has fully gone by. The server reads a day in the barn's zone; this is only a reason not to
// offer something, so a day counts as gone once it is over where the reader is.
export const timingHasPassed = (timing, now = Date.now()) => {
  if (timing?.mode === "exact") return Date.parse(timing.at) < now;
  if (timing?.mode === "window") return Date.parse(timing.window_end) < now;
  if (timing?.mode === "day") return String(timing.day) < localDay(now);
  return false;
};

// One id per intended write, so sending it again after a lost response is the same write.
export const newOperationId = () => globalThis.crypto?.randomUUID?.() || `visit-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;

// A datetime-local value is the reader's own clock; the server takes a time with an offset.
const toInstant = (local) => new Date(local).toISOString();
// Built from the local fields, with no arithmetic on the clock: shifting by the offset goes wrong by an hour
// just after the clocks change.
const toLocalInput = (instant) => {
  const at = new Date(instant);
  if (Number.isNaN(at.getTime())) return "";
  return `${localDay(at)}T${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
};

export const EMPTY_TIMING = { mode: "day", day: "", window_start: "", window_end: "", at: "" };
export const timingForm = (timing) => ({
  ...EMPTY_TIMING, mode: timing?.mode || "day", day: timing?.day || "", at: timing?.at ? toLocalInput(timing.at) : "",
  window_start: timing?.window_start ? toLocalInput(timing.window_start) : "", window_end: timing?.window_end ? toLocalInput(timing.window_end) : "",
});
export const timingBody = (form) => {
  if (form.mode === "exact") return { mode: "exact", at: toInstant(form.at) };
  if (form.mode === "window") return { mode: "window", window_start: toInstant(form.window_start), window_end: toInstant(form.window_end) };
  return { mode: "day", day: form.day };
};
// A date field takes a mistyped year such as 20266 or 202: the first would throw when it is turned into an
// instant, and core.provider_visits takes only 2000 to 2099.
const unreadable = (local) => {
  if (!local) return false;
  const year = Number(/^(\d{4})-/.exec(local)?.[1]);
  return !(year >= 2000 && year <= 2099) || Number.isNaN(Date.parse(local));
};
export const dateProblem = (day) => (unreadable(day) ? "Check the date." : null);
export const timingProblem = (form) => {
  if (form.mode === "day") return dateProblem(form.day);
  if (form.mode === "exact") return unreadable(form.at) ? "Check the date and time." : null;
  if (unreadable(form.window_start) || unreadable(form.window_end)) return "Check the date and time.";
  return form.window_start && form.window_end && form.window_end <= form.window_start ? "The end of the window must be after the start." : null;
};
export const timingComplete = (form) => {
  if (timingProblem(form)) return false;
  if (form.mode === "exact") return Boolean(form.at);
  if (form.mode === "window") return Boolean(form.window_start && form.window_end);
  return Boolean(form.day);
};
