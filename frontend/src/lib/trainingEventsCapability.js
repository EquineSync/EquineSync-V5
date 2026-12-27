import { useEffect, useState } from "react";
import { api } from "./api";
import { useAuth } from "../context/AuthContext";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";

// FF-17: whether training events are switched on here, and the riders this person decides events for as their guardian.
// Asked once per signed-in person and barn, and forgotten at sign-out, because the riders are that person's.
const off = { available: false, results: false, actsFor: [] };
// The server wasn't reached, so what this login may open isn't known. The next reader asks again.
const unread = { ...off, failed: true };
let pending = null;
let pendingFor = null;
function readCapabilities(who) {
  if (pendingFor !== who) { pending = null; pendingFor = who; }
  if (!pending) {
    const request = Promise.resolve()
      .then(() => api.get("/training-events/capabilities"))
      .then(response => {
        const data = response?.data;
        if (!data || typeof data !== "object") throw new Error("Missing training event capabilities");
        const available = data.available === true;
        return { available, results: available && data.results === true,
          actsFor: Array.isArray(data.acts_for) ? data.acts_for : [] };
      })
      .catch(() => { if (pending === request) pending = null; return unread; });
    pending = request;
  }
  return pending;
}
export function trainingEventsAvailable(who = null) {
  return readCapabilities(who).then(answer => answer.available);
}
export function resetTrainingEventsAvailable() {
  pending = null;
  pendingFor = null;
  return true;
}
registerRecoveryLifecycle({ seal: async () => resetTrainingEventsAvailable() });

// The logins whose role opens the event pages. Any other login has them for the riders it acts for (actsFor).
export const TRAINING_EVENT_ROLES = ["admin", "barn_manager", "trainer", "horse_owner", "parent", "rider"];
export const opensTrainingEvents = (user, answer) =>
  answer?.available === true && (TRAINING_EVENT_ROLES.includes(user?.role) || answer.actsFor.length > 0);

// The answer for the person signed in now: null until it is known. A higher ``attempt`` asks again after a failed read.
export function useTrainingEventCapabilities(enabled = true, attempt = 0) {
  const auth = useAuth();
  const who = auth?.user ? `${auth.user.id}:${auth.user.barn_id || ""}:${auth.user.role || ""}` : null;
  const [held, setHeld] = useState(null);
  useEffect(() => {
    if (!enabled) return undefined;
    let live = true;
    readCapabilities(who).then(answer => { if (live) setHeld({ who, attempt, answer }); });
    return () => { live = false; };
  }, [enabled, who, attempt]);
  if (!enabled) return off;
  return held && held.who === who && held.attempt === attempt ? held.answer : null;
}
export function useTrainingEventsAvailable(enabled = true) {
  const result = useTrainingEventCapabilities(enabled);
  return result === null ? null : result.available;
}
