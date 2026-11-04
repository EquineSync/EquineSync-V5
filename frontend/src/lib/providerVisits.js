import { fmtDateTime } from "./api";

// Words for the shapes core/provider_visits.py and core/provider_visit_requests.py return.
export const CATEGORY_LABEL = { vet: "Veterinary", farrier: "Farrier", body_worker: "Bodywork", rehab: "Rehab", other: "Other" };

// A day-only visit has no time, so it is read as that calendar day wherever the reader is: parsed as an
// instant it would show the day before anywhere west of UTC.
const dayLabel = (day) => {
  const [year, month, date] = String(day).split("-").map(Number);
  if (!year || !month || !date) return String(day);
  return new Date(year, month - 1, date).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
};

export const timingLabel = (timing) => {
  if (timing?.mode === "exact") return fmtDateTime(timing.at);
  if (timing?.mode === "window") return `${fmtDateTime(timing.window_start)} to ${fmtDateTime(timing.window_end)}`;
  if (timing?.mode === "day") return dayLabel(timing.day);
  return "No time set";
};
