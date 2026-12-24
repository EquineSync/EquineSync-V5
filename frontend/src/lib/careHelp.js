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
// The settings read is for barn leads. Other barn staff are refused with this reason while the routes are mounted; any
// other answer (404 when the switch is off, a facility or session refusal) is not "here".
// Never change these words, a titles sweep included. An older copy of the app, such as a tab left open across a release
// or a phone build, matches routes/care_help.py's answer to them letter for letter. One server version said "Need Help",
// so capitals are ignored here.
export const LEAD_REFUSAL = "Barn management or a trainer reviews Need help";
const isLeadRefusal = (detail) => typeof detail === "string" && detail.toLowerCase() === LEAD_REFUSAL.toLowerCase();

let probe = null;
let absent = false;   // the server answered "not here" (404): the routes are not mounted
let refusal = null;   // the server refused this reader in its own words (not the lead-only refusal)

// Asked once per page load for the menu; a "not here" answer is kept, any other failure is asked again next time.
export function careHelpAvailable() {
  if (!probe) {
    probe = Promise.resolve()
      .then(() => api.get(SETTINGS))
      .then((response) => {
        refusal = null;
        const known = typeof response?.data?.need_help_enabled === "boolean";
        if (!known) probe = null;   // an answer that says nothing is asked again
        return known;
      })
      .catch((e) => {
        const status = e?.response?.status;
        const detail = e?.response?.data?.detail;
        if (status === 403 && isLeadRefusal(detail)) return true;
        refusal = status === 403 && typeof detail === "string" ? detail : null;
        if (status === 404) absent = true;
        else probe = null;
        return false;
      });
  }
  return probe;
}

// False after a probe that could not tell (a refusal of another kind, a server error, no connection): the page then
// says it could not reach Need help, never that Need help does not exist.
export function careHelpKnownAbsent() {
  return absent;
}

// The server's own words when it refused this reader for a reason of its own (for example "Email not verified", or an
// account awaiting review). Read it as the probe answers: it is replaced by the next probe.
export function careHelpRefusal() {
  return refusal;
}

export function resetCareHelpAvailable() {
  probe = null;
  absent = false;
  refusal = null;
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
