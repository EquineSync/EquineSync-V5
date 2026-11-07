import React, { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { AgeRow } from "./MissingAgesPrompt";

// Read alignment: a guardian link counts only for a ward known to be a minor, so a horse is missing from this page until
// the ward's age is on file. The list is empty unless HLC_FEATURES names known_minor_guardians. It names the ward and
// never the horse, as this ward may be an adult.
export default function WardAgeNotice({ onSaved }) {
  const [wards, setWards] = useState([]);
  const load = useCallback(() => api.get("/owner-portal/wards-waiting-on-an-age")
    .then((r) => setWards(r.data?.items || [])).catch(() => setWards([])), []);
  useEffect(() => { load(); }, [load]);
  if (!wards.length) return null;
  const saved = () => { load(); onSaved?.(); };
  return (
    <div className="bg-brand-slate border-l-4 border-brand-lilac p-4 mb-5 text-[13px] rounded-r-md" data-testid="ward-age-notice">
      <div className="font-medium text-white mb-1">A date of birth is needed</div>
      {wards.map((ward) => (
        <div key={ward.target_id} className="mt-2" data-testid={`ward-age-${ward.target_id}`}>
          <p className="text-equine-platinum/85 mb-2">
            Horses owned by {ward.name} can&apos;t show here until {ward.name}&apos;s date of birth is on file.
            {ward.can_add ? " Add it below, or ask your barn." : " Ask your barn to add it."}
          </p>
          {ward.can_add && <AgeRow item={ward} onSaved={saved} />}
        </div>
      ))}
    </div>
  );
}
