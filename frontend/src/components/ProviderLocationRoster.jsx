import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { Card } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-26-R001: every horse currently granted to this provider, grouped by the barn it is in now
// (GET /service-provider/roster, core/provider_roster.py). Nothing shows until the roster answers: where the switch is
// off it answers 404, and a read that fails for any other reason cannot tell, so it shows nothing either. Past the
// server's ceiling it refuses the whole roster rather than cut it, and says so; those words are shown.
// Horses are kept apart by id: two horses with the same name stay two rows, and each says which record it is.
// A ledger share is made by the horse's owner, its trainer or the barn's admin or manager (core/horse_ledger_grants
// .grantor_role), and the roster does not say which, so its label names nobody.
const SOURCE = { assignment: "Barn-approved access", fd27_grant: "Ledger access" };
const words = (value) => String(value || "").replace(/_/g, " ");
const capital = (value) => { const text = words(value); return text ? text[0].toUpperCase() + text.slice(1) : ""; };

export default function ProviderLocationRoster() {
  const [roster, setRoster] = useState(null);
  const [refusal, setRefusal] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => { setRoster(null); setRefusal(null); });
  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/service-provider/roster", requestConfig);
      if (current() && data && Array.isArray(data.locations)) { setRoster(data); setRefusal(null); }
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (current() && detail?.code === "roster_too_large") setRefusal(detail.message);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  if (refusal) {
    return (
      <Card hover={false} className="mb-6" data-testid="provider-roster">
        <h2 className="text-equine-ink font-display text-xl">Horses by location</h2>
        <p role="alert" className="text-[13px] text-equine-inkMuted mt-2" data-testid="provider-roster-too-large">{refusal}</p>
      </Card>
    );
  }
  if (!roster) return null;
  const names = {};
  for (const location of roster.locations) {
    for (const horse of location.horses || []) {
      const key = (horse.name || "").trim().toLowerCase();
      names[key] = (names[key] || 0) + 1;
    }
  }
  return (
    <Card hover={false} className="mb-6" data-testid="provider-roster">
      <h2 className="text-equine-ink font-display text-xl">Horses by location</h2>
      <p className="text-[13px] text-equine-inkMuted mt-1">
        Every horse currently shared with you, under the barn it is in now (or apart, if it is not at a barn), with what
        you are shared for. A horse that has left the barn its access was granted for is not listed.
      </p>
      <p className="text-[12.5px] text-equine-inkMuted mt-2" data-testid="provider-roster-count">
        {roster.horse_count === 1 ? "1 horse" : `${roster.horse_count} horses`}
        {" at "}{roster.location_count === 1 ? "1 location" : `${roster.location_count} locations`}
      </p>
      {roster.locations.length === 0 ? (
        <p className="text-[13px] text-equine-inkMuted mt-3" data-testid="provider-roster-empty">No horses are shared with you right now.</p>
      ) : roster.locations.map((location) => (
        <section key={location.barn_id || "none"} className="mt-5" data-testid={`provider-roster-location-${location.barn_id || "none"}`}>
          <h3 className="text-equine-ink text-[15px]">
            {location.barn_id ? (location.barn_name || "A barn") : "Not at a barn"}
            <span className="text-[12.5px] text-equine-inkMuted"> · {location.horse_count === 1 ? "1 horse" : `${location.horse_count} horses`}</span>
          </h3>
          <ul className="mt-2 grid gap-2">
            {(location.horses || []).map((horse) => {
              const shared = names[(horse.name || "").trim().toLowerCase()] > 1;
              const facts = [horse.breed, horse.sex, horse.age != null && horse.age !== "" ? `age ${horse.age}` : null,
                horse.discipline, horse.status].filter(Boolean).map(words).join(" · ");
              return (
                <li key={horse.id} className="rounded-lg border border-equine-hairline p-3" data-testid={`provider-roster-horse-${horse.id}`}>
                  <div className="text-equine-ink">{horse.name || "A horse"}</div>
                  {shared ? (
                    <div className="text-[12px] text-equine-inkMuted" data-testid={`provider-roster-ref-${horse.id}`}>
                      Another horse in your roster has this name. This one is record …{String(horse.id).slice(-6)}.
                    </div>
                  ) : null}
                  {facts ? <div className="text-[12.5px] text-equine-inkMuted mt-1">{facts}</div> : null}
                  {horse.allergies?.length ? <div className="text-[12.5px] text-equine-ink mt-1">Allergies: {horse.allergies.join(", ")}</div> : null}
                  <ul className="mt-1 text-[12.5px] text-equine-inkMuted">
                    {(horse.services || []).map((service, i) => (
                      <li key={i} data-testid={`provider-roster-service-${horse.id}`}>
                        {capital(service.category) || "Service"} · {SOURCE[service.source] || "Shared access"}
                        {service.last_service_date ? ` · last service ${fmtDate(service.last_service_date)}` : ""}
                        {service.next_due_date ? ` · next due ${fmtDate(service.next_due_date)}` : ""}
                      </li>
                    ))}
                  </ul>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </Card>
  );
}
