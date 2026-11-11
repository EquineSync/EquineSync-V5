import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

// FF-10-R003 / founder C58: a dose records administered, partial, not given, refused or error, with the amount actually
// given and the time, and a reason where one is needed (core/care_dose_outcomes.py). The server answers what each word
// asks for only where CARE_DOSE_OUTCOMES_ENABLED is on (404 when off); this file only reads that answer.
export const DOSE_OUTCOMES = "/care/dose-outcomes";

// The server's rules as of this change (core/care_dose_outcomes.py rules()), used only while it can't be asked and no
// answer has been kept on this device: a dose is never recorded without its amount because the network is down.
export const FALLBACK_RULES = {
  outcomes: [
    { outcome: "done", word: "administered", amount: true, reason: false },
    { outcome: "partial", word: "partial", amount: true, reason: true },
    { outcome: "skipped", word: "not given", amount: false, reason: true },
    { outcome: "refused", word: "refused", amount: false, reason: true },
    { outcome: "issue", word: "error", amount: true, reason: true },
  ],
  amount_pattern: "^\\s*\\d+(?:\\.\\d+)?\\s*(?:mg|g|mcg|ml|cc|l|tablet|tablets|tab|tabs|capsule|capsules|cap|caps|scoop|scoops|drop|drops|unit|units|oz)\\s*$",
  clock_skew_seconds: 300,
};
const KEPT = "equinesync.doseOutcomes";
const FRESH_MS = 5 * 60 * 1000;   // an answer is asked again after this, so a page left open sees the switch change

const keep = (value) => {
  try { window.localStorage.setItem(KEPT, JSON.stringify(value)); } catch { /* a device that keeps nothing asks again */ }
};
const forget = () => {
  try { window.localStorage.removeItem(KEPT); } catch { /* nothing kept */ }
};
const kept = () => {
  try {
    const value = JSON.parse(window.localStorage.getItem(KEPT) || "null");
    return value && value.state === "on" && Array.isArray(value.rules?.outcomes) ? value : null;
  } catch { return null; }
};

let probe = null;
let askedAt = 0;

// {state: "on", rules} | {state: "off"} | {state: "unknown"}. Only a 404 is "off"; a failure is "unknown" and is asked
// again next time, and any answer is asked again after a few minutes. The rules of an "on" answer are kept on this
// device for when it can't be asked.
export function doseOutcomeState() {
  if (probe && Date.now() - askedAt > FRESH_MS) probe = null;
  if (!probe) {
    askedAt = Date.now();
    probe = Promise.resolve()
      .then(() => api.get(DOSE_OUTCOMES))
      .then((response) => {
        if (!Array.isArray(response?.data?.outcomes)) throw new Error("not the rules");
        const answer = { state: "on", rules: response.data };
        keep(answer);
        return answer;
      })
      .catch((e) => {
        if (e?.response?.status === 404) { forget(); return { state: "off" }; }
        probe = null;
        return { state: "unknown" };
      });
  }
  return probe;
}

export function resetDoseOutcomeRules() {
  probe = null;
}

// What to record with: the rules where the switch is on, null only where the server has just said it is off. Unknown
// never falls back to "off" (the switch may have been turned on since): it uses the last rules kept on this device,
// else FALLBACK_RULES. A dose then asks for its amount and why, which the server accepts whether the switch is on or off.
export function rulesFor(answer) {
  if (answer.state === "on") return answer.rules;
  if (answer.state === "off") return null;
  return kept()?.rules || FALLBACK_RULES;
}

// Asked again when the window regains focus or the device comes back online. confirmOff() asks again (within the
// freshness above) before a dose is recorded the old way, and switches the screen to the form if the switch is not off.
export function useDoseOutcomes() {
  const [rules, setRules] = useState(() => rulesFor({ state: "unknown" }));
  const confirmOff = useCallback(async () => {
    const answer = await doseOutcomeState();
    if (answer.state === "off") return true;
    setRules(rulesFor(answer));
    return false;
  }, []);
  useEffect(() => {
    let live = true;
    const ask = () => doseOutcomeState().then((answer) => { if (live) setRules(rulesFor(answer)); });
    const askAgain = () => { resetDoseOutcomeRules(); ask(); };
    ask();
    window.addEventListener("focus", askAgain);
    window.addEventListener("online", askAgain);
    return () => { live = false; window.removeEventListener("focus", askAgain); window.removeEventListener("online", askAgain); };
  }, []);
  return { rules, confirmOff };
}

// Today: a dose is left to the Medications screen where the switch is known to be on: the server says so, or (when it
// can't be asked) this device kept its rules. Unknown with nothing kept records as before: offline, the Medications
// screen can't load its list either, and a dose the server then refuses stays visible in the queue to record again.
export async function dosesLeftToMedications() {
  const answer = await doseOutcomeState();
  return answer.state === "on" || (answer.state === "unknown" && Boolean(kept()));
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
