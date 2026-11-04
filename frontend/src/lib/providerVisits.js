import { fmtDateTime } from "./api";

// Words for the shapes core/provider_visits.py and core/provider_visit_requests.py return.
export const CATEGORY_LABEL = { vet: "Veterinary", farrier: "Farrier", body_worker: "Bodywork", rehab: "Rehab", other: "Other" };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// A day-only visit has no time, so it never goes through a Date: as an instant it would read as the day
// before anywhere west of UTC.
const dayLabel = (day) => {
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
