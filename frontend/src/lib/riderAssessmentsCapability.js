import { useEffect, useState } from "react";
import { api } from "./api";

// FF-16-R008: whether rider assessments are switched on here and this person
// may use them. The rubric answers only then (404 while the switch is off, 403
// for anyone who is not the barn's trainers or management), so the menu entry
// follows it. Asked once per page load and shared, so pages that remount do not
// ask again.
let pending = null;

export function riderAssessmentsAvailable() {
  if (!pending) {
    pending = Promise.resolve()
      .then(() => api.get("/rider-rubric"))
      .then((response) => Boolean(response?.data?.rubric_version))
      .catch(() => {
        pending = null; // ask again next time rather than remembering a failure
        return false;
      });
  }
  return pending;
}

export function resetRiderAssessmentsAvailable() {
  pending = null;
}

// null while the server has not answered yet, then true or false.
export function useRiderAssessmentsAvailable(enabled = true) {
  const [available, setAvailable] = useState(null);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    riderAssessmentsAvailable().then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled]);
  return available;
}
