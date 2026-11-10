import { useEffect, useState } from "react";
import { api } from "./api";

// FF-10: whether grouped provider visits are switched on here. Their routes
// are mounted only when they are, so a signed-in read of the list answers it
// (404 when off; only the list's own shape counts as on). Asked once per page
// load and shared; a "not here" answer is kept, any other failure is asked
// again next time.
let pending = null;

// Who uses group visits: barn management organises them; anyone may own a horse (a trainer, a rider, staff), and
// the server decides who is on a horse's owner side. Shared by the routes and the menu so they never differ.
export const GROUP_VISIT_MANAGEMENT_ROLES = ["admin", "barn_owner", "barn_manager"];
export const GROUP_VISIT_OWNER_SIDE_ROLES = ["horse_owner", "parent", "rider", "trainer", "groom", "working_student"];

export function groupVisitsAvailable() {
  if (!pending) {
    pending = Promise.resolve()
      .then(() => api.get("/care/group-visits"))
      .then((response) => Array.isArray(response?.data?.items))   // the group-visit list itself, nothing else
      .catch((e) => {
        if (e?.response?.status !== 404) pending = null;
        return false;
      });
  }
  return pending;
}

export function resetGroupVisitsAvailable() {
  pending = null;
}

export function useGroupVisitsAvailable(enabled = true) {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    groupVisitsAvailable().then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled]);
  return available;
}
