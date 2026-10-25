import { useEffect, useState } from "react";
import { api } from "./api";

// FF-17: whether this environment has training events switched on. Asked
// once per page load and shared, so pages that remount do not ask again.
let pending = null;

export function trainingEventsAvailable() {
  if (!pending) {
    pending = Promise.resolve()
      .then(() => api.get("/training-events/capabilities"))
      .then((response) => Boolean(response?.data?.available))
      .catch(() => {
        pending = null; // ask again next time rather than remembering a failure
        return false;
      });
  }
  return pending;
}

export function resetTrainingEventsAvailable() {
  pending = null;
}

// null while the server has not answered yet, then true or false.
export function useTrainingEventsAvailable(enabled = true) {
  const [available, setAvailable] = useState(null);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    trainingEventsAvailable().then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled]);
  return available;
}
