import React, { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { AgeRow } from "./MissingAgesPrompt";

// Read alignment: a guardian link counts only for a ward known to be a minor, so a ward's horse is missing from this page
// until their age is on file, and may stay missing if they turn out to be an adult. The list is empty unless the
// known_minor_guardians switch is on. It names the ward and never the horse, as this ward may be an adult.
export default function WardAgeNotice({ onSaved }) {
  const [wards, setWards] = useState([]);
  const load = useCallback(() => api.get("/owner-portal/wards-waiting-on-an-age")
    .then((r) => setWards(r.data?.items || [])).catch(() => setWards([])), []);
  useEffect(() => { load(); }, [load]);
  if (!wards.length) return null;
  const saved = () => { load(); onSaved?.(); };
  return (
    <div className="equine-card p-6 mb-8 text-[13px]" data-testid="ward-age-notice">
      <div className="font-medium text-equine-ink mb-1">A date of birth is needed</div>
      {wards.map((ward) => (
        <div key={ward.target_id} className="mt-2" data-testid={`ward-age-${ward.target_id}`}>
          <p className="text-equine-ink mb-2">
            We need {ward.name}&apos;s date of birth before you can act for them here. Until then, horses they own won&apos;t show on this page.
            {ward.can_add ? " Add it below, or ask your barn." : " Ask your barn to add it."}
          </p>
          {ward.can_add && <AgeRow item={ward} onSaved={saved} />}
        </div>
      ))}
    </div>
  );
}
