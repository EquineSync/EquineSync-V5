import { useEffect, useState } from "react";
import { api } from "./api";
import { useAuth } from "../context/AuthContext";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";

// FF-20: whether this environment has facility maintenance switched on, and
// what this person may do there. Asked once per signed-in person and barn,
// and forgotten at sign-out, because the answer is about that person.
let pending = null;
let pendingFor = null;

export function maintenanceCapabilities(who = null) {
  if (pendingFor !== who) { pending = null; pendingFor = who; }
  if (!pending) {
    pending = Promise.resolve()
      .then(() => api.get("/facility-maintenance/capabilities"))
      .then((response) => response?.data || { enabled: false })
      .catch(() => {
        pending = null; // ask again next time rather than remembering a failure
        return { enabled: false };
      });
  }
  return pending;
}

export function resetMaintenanceCapabilities() {
  pending = null;
  pendingFor = null;
  return true;
}
registerRecoveryLifecycle({ seal: async () => resetMaintenanceCapabilities() });

// null while the server has not answered yet, then the capabilities object.
export function useMaintenanceCapabilities(enabled = true) {
  const auth = useAuth();
  const who = auth?.user ? `${auth.user.id}:${auth.user.barn_id || ""}:${auth.user.role || ""}` : null;
  const [caps, setCaps] = useState(null);
  useEffect(() => {
    if (!enabled) {
      setCaps({ enabled: false });
      return undefined;
    }
    let live = true;
    setCaps(null);
    maintenanceCapabilities(who).then((value) => { if (live) setCaps(value); });
    return () => { live = false; };
  }, [enabled, who]);
  return caps;
}
