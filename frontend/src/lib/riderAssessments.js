import { useCallback, useRef } from "react";

// FF-16-R008: shared labels for rider assessment screens. Words, not numbers: the rubric has no scores.
export const RATING_LABELS = { not_shown: "Not shown", developing: "Developing", secure: "Secure" };
export const RATINGS = ["not_shown", "developing", "secure"];

const DISCIPLINES = {
  flatwork: "Flatwork", jumping: "Jumping", horse_care: "Horse care and handling", dressage: "Dressage",
  cross_country: "Cross-country", western: "Western", eventing: "Eventing",
};
export const disciplineLabel = (key) => DISCIPLINES[key] || key;

export const dayLabel = (day) => {
  const date = day ? new Date(`${day}T12:00:00`) : null;
  return date && !Number.isNaN(date.valueOf()) ? date.toLocaleDateString([], { dateStyle: "medium" }) : "date not recorded";
};

export const newRequestId = () => (globalThis.crypto?.randomUUID?.() || `ra-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`);

// One request id per payload: resending the same save is a replay (never a second record), and an
// edited save gets a new id (never refused as a reused one). After a success, the next save is new.
export function useRequestIds() {
  const last = useRef({ key: null, id: null });
  const idFor = useCallback((payload) => {
    const key = JSON.stringify(payload);
    if (last.current.key !== key) last.current = { key, id: newRequestId() };
    return last.current.id;
  }, []);
  const reset = useCallback(() => { last.current = { key: null, id: null }; }, []);
  return { idFor, reset };
}

export const errorText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
