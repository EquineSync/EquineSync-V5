import { useEffect, useState } from "react";
import { api } from "./api";
import { useAuth } from "../context/AuthContext";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";

// FF-16-R002/R006: whether rider practice lists are switched on here (404 while
// the switch is off), so the menu entry follows it. Who may keep a given rider's
// list is decided per rider. Asked once per signed-in person and barn, and forgotten at
// sign-out; a 404 or 403 is remembered, and any other failure (network, server
// error, rate limit) is asked again (the phone drawer remounts the sidebar on every open).
let pending = null;
let pendingFor = null;

export function riderPracticeAvailable(who = null) {
  if (pendingFor !== who) { pending = null; pendingFor = who; }
  if (!pending) {
    const asked = Promise.resolve()
      .then(() => api.get("/practice/available"))
      .then((response) => response?.data?.available === true)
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

export function resetRiderPracticeAvailable() {
  pending = null;
  pendingFor = null;
  return true;
}
registerRecoveryLifecycle({ seal: async () => resetRiderPracticeAvailable() });

// null while the server has not answered yet, then true or false.
export function useRiderPracticeAvailable(enabled = true) {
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
    riderPracticeAvailable(who).then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled, who]);
  return available;
}
