import { useEffect, useState } from "react";
import { api } from "./api";
import { useAuth } from "../context/AuthContext";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";

// FF-16-R008: whether rider assessments are switched on here and this person
// may use them. The rubric answers only then (404 while the switch is off, 403
// for anyone who is not the barn's trainers or management), so the menu entry
// follows it. Asked once per signed-in person and barn, and forgotten at
// sign-out; a 404 or 403 is remembered, and any other failure (network, server
// error, rate limit) is asked again (the phone drawer remounts the sidebar on every open).
let pending = null;
let pendingFor = null;

export function riderAssessmentsAvailable(who = null) {
  if (pendingFor !== who) { pending = null; pendingFor = who; }
  if (!pending) {
    const asked = Promise.resolve()
      .then(() => api.get("/rider-rubric"))
      .then((response) => Boolean(response?.data?.rubric_version))
      .catch((error) => {
        const status = error?.response?.status;
        // 404 (switch off) and 403 (not for this person) are answers; anything else is asked again next time.
        if (status !== 404 && status !== 403 && pending === asked) pending = null;
        return false;
      });
    pending = asked;
  }
  return pending;
}

export function resetRiderAssessmentsAvailable() {
  pending = null;
  pendingFor = null;
  return true;
}
registerRecoveryLifecycle({ seal: async () => resetRiderAssessmentsAvailable() });

// null while the server has not answered yet, then true or false.
export function useRiderAssessmentsAvailable(enabled = true) {
  const auth = useAuth();
  const who = auth?.user ? `${auth.user.id}:${auth.user.barn_id || ""}:${auth.user.role || ""}` : null;
  const [available, setAvailable] = useState(null);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    setAvailable(null);
    riderAssessmentsAvailable(who).then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled, who]);
  return available;
}
