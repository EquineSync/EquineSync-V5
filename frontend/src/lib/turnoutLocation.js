import { useEffect, useState } from "react";
import { api } from "./api";

// C72/C73 (founder 11:33Z; lead, 3 Nov): a new horse's stall and turnout group are set by barn management, or by a
// trainer where no one else manages the barn, never by the owner side; an owner adding their own horse answers
// whether the barn holds standing care authority over its turnout time. The server decides and refuses otherwise;
// the add-horse forms only show (and send) what this person may fill. Location shows until the server answers.
export const LOCATION_FIELD_KEYS = ["stall", "turnout_group"];
export const AUTHORITY_FIELD = {
  key: "facility_care_authority", label: "Turnout time decisions", kind: "select", full: true,
  opts: [{ v: "true", l: "The barn decides; I'm told each time" }, { v: "false", l: "Ask me before each change" }],
};

export function useNewHorseTurnout() {
  const [caps, setCaps] = useState({ setsLocation: true, choosesAuthority: false });
  useEffect(() => {
    let live = true;
    api.get("/trainer-authority/capabilities")
      .then((r) => { if (live) setCaps({ setsLocation: r.data?.sets_location !== false, choosesAuthority: r.data?.chooses_authority === true }); })
      .catch(() => {});
    return () => { live = false; };
  }, []);
  return caps;
}

export const newHorseFields = (fields, caps) => [
  ...(caps.setsLocation ? fields : fields.filter((f) => !LOCATION_FIELD_KEYS.includes(f.key))),
  ...(caps.choosesAuthority ? [AUTHORITY_FIELD] : []),
];

// A form keeps values typed before a field was hidden (or restored from a held draft); never send them.
export const newHorsePayload = (payload, caps) => {
  const out = { ...payload };
  if (!caps.setsLocation) LOCATION_FIELD_KEYS.forEach((k) => { delete out[k]; });
  if (!caps.choosesAuthority) delete out[AUTHORITY_FIELD.key];
  return out;
};
