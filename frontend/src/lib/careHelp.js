import { useEffect, useState } from "react";
import { api } from "./api";

// FF-09-R006 / FF-41-R003: staff Need help and direct contacts (core/care_help.py). Its routes are mounted only where
// CARE_NEED_HELP_ENABLED is on, and then Need help itself stays off per barn until barn management turns it on. The
// server decides who may ask, who receives, who may acknowledge, take or close, and every state shown; this file only
// asks whether the routes are here.
export const HELP_HOME = "/care/help";
export const SETTINGS = "/care-help/settings";
export const STAFF_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
export const LEAD_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];
export const MANAGEMENT_ROLES = ["admin", "barn_owner", "barn_manager"];
// The settings read is for barn leads. Other barn staff are refused with this exact reason while the routes are
// mounted; any other answer (404 when the switch is off, a facility or session refusal) is not "here".
const LEAD_REFUSAL = "Barn management or a trainer reviews Need help";

let probe = null;

// Asked once per page load for the menu; a "not here" answer is kept, any other failure is asked again next time.
export function careHelpAvailable() {
  if (!probe) {
    probe = Promise.resolve()
      .then(() => api.get(SETTINGS))
      .then((response) => typeof response?.data?.need_help_enabled === "boolean")
      .catch((e) => {
        const status = e?.response?.status;
        if (status === 403 && e?.response?.data?.detail === LEAD_REFUSAL) return true;
        if (status !== 404) probe = null;
        return false;
      });
  }
  return probe;
}

export function resetCareHelpAvailable() {
  probe = null;
}

export function useCareHelpAvailable(enabled = true) {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    const ask = () => careHelpAvailable().then((value) => { if (live) setAvailable(value); });
    ask();
    window.addEventListener("focus", ask);
    return () => { live = false; window.removeEventListener("focus", ask); };
  }, [enabled]);
  return available;
}
