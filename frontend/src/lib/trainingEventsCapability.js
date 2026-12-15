import { useEffect, useState } from "react";
import { api } from "./api";

const off = { available: false, results: false };
let pending = null;
function readCapabilities() {
  if (!pending) {
    const request = Promise.resolve()
      .then(() => api.get("/training-events/capabilities"))
      .then(response => {
        const data = response?.data;
        if (!data || typeof data !== "object") throw new Error("Missing training event capabilities");
        return { available: data.available === true, results: data.available === true && data.results === true };
      })
      .catch(() => { if (pending === request) pending = null; return off; });
    pending = request;
  }
  return pending;
}
export function trainingEventsAvailable() {
  return readCapabilities().then(answer => answer.available);
}
export function resetTrainingEventsAvailable() {
  pending = null;
}
export function useTrainingEventCapabilities(enabled = true) {
  const [answer, setAnswer] = useState(null);
  useEffect(() => {
    if (!enabled) { setAnswer(off); return undefined; }
    let live = true;
    readCapabilities().then(result => { if (live) setAnswer(result); });
    return () => { live = false; };
  }, [enabled]);
  return answer;
}
export function useTrainingEventsAvailable(enabled = true) {
  const result = useTrainingEventCapabilities(enabled);
  return result === null ? null : result.available;
}
