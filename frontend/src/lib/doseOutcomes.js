import { useEffect, useState } from "react";
import { api } from "./api";

// FF-10-R003 / founder C58: a dose records administered, partial, not given, refused or error, with the amount actually
// given and the time, and a reason where one is needed (core/care_dose_outcomes.py). The server answers what each word
// asks for only where CARE_DOSE_OUTCOMES_ENABLED is on (404 when off); this file only reads that answer.
export const DOSE_OUTCOMES = "/care/dose-outcomes";

let probe = null;

// Asked once per page load; a "not here" answer is kept, any other failure is asked again next time.
export function doseOutcomeRules() {
  if (!probe) {
    probe = Promise.resolve()
      .then(() => api.get(DOSE_OUTCOMES))
      .then((response) => (Array.isArray(response?.data?.outcomes) ? response.data : null))
      .catch((e) => {
        if (e?.response?.status !== 404) probe = null;
        return null;
      });
  }
  return probe;
}

export function resetDoseOutcomeRules() {
  probe = null;
}

// The rules where the switch is on, else null: {outcomes: [{outcome, word, amount, reason}], amount_pattern,
// clock_skew_seconds}.
export function useDoseOutcomes() {
  const [rules, setRules] = useState(null);
  useEffect(() => {
    let live = true;
    doseOutcomeRules().then((value) => { if (live) setRules(value); });
    return () => { live = false; };
  }, []);
  return rules;
}

// The planned amount, offered for the person to confirm or change: never saved without being shown.
export const plannedAmount = (payload = {}) =>
  [payload.dose, payload.unit].filter((part) => part !== undefined && part !== null && part !== "").join(" ");

// A datetime-local value ("2026-11-11T08:30") as a full ISO time with this device's zone, as the server requires.
export const withZone = (local) => {
  if (!local) return null;
  const moment = new Date(local);
  return Number.isNaN(moment.getTime()) ? null : moment.toISOString();
};

export const localNow = () => {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}`;
};

// The amount pattern the server checks, case-insensitive as it is there. An unreadable pattern accepts nothing.
export const amountMatcher = (pattern) => {
  try { return new RegExp(pattern, "i"); } catch { return /$^/; }
};
