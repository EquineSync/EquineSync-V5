import { useEffect, useState } from "react";
import { api } from "./api";

// FF-12: whether this environment has arrival checklists switched on. Asked
// once per page load and shared, so pages that remount do not ask again.
let pending = null;

export function arrivalsAvailable() {
  if (!pending) {
    pending = Promise.resolve()
      .then(() => api.get("/horse-stays/capabilities"))
      .then((response) => Boolean(response?.data?.available))
      .catch(() => {
        pending = null; // ask again next time rather than remembering a failure
        return false;
      });
  }
  return pending;
}

export function resetArrivalsAvailable() {
  pending = null;
}

export function useArrivalsAvailable(enabled = true) {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    arrivalsAvailable().then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled]);
  return available;
}
