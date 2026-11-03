import { useEffect, useState } from "react";
import { api } from "./api";

// C72 (founder 11:33Z, lead 3 Nov): a new horse's stall and turnout group are set by barn management, or by a trainer
// where no one else manages the barn, never by the owner side. The server decides (and refuses otherwise); the
// add-horse forms only leave out fields this person may not fill. Shown until the server says otherwise.
export const LOCATION_FIELD_KEYS = ["stall", "turnout_group"];

export function useSetsTurnoutLocation() {
  const [sets, setSets] = useState(true);
  useEffect(() => {
    let live = true;
    api.get("/trainer-authority/capabilities")
      .then((r) => { if (live) setSets(r.data?.sets_location !== false); })
      .catch(() => {});
    return () => { live = false; };
  }, []);
  return sets;
}

export const withoutLocation = (fields, sets) => (sets ? fields : fields.filter((f) => !LOCATION_FIELD_KEYS.includes(f.key)));
