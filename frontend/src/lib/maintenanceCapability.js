import { useEffect, useState } from "react";
import { api } from "./api";

// FF-20: whether this environment has facility maintenance switched on, and
// what this person may do there. Asked once per page load and shared.
let pending = null;

export function maintenanceCapabilities() {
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
}

// null while the server has not answered yet, then the capabilities object.
export function useMaintenanceCapabilities(enabled = true) {
  const [caps, setCaps] = useState(null);
  useEffect(() => {
    if (!enabled) {
      setCaps({ enabled: false });
      return undefined;
    }
    let live = true;
    maintenanceCapabilities().then((value) => { if (live) setCaps(value); });
    return () => { live = false; };
  }, [enabled]);
  return caps;
}
