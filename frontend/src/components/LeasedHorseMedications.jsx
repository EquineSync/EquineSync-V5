import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { MedicationsGiven } from "./OwnerCareRecords";

// Founder answer 11, 9 Nov 2026 07:56Z: "an active leasee may see medication list and the medication given list".
// The lead's ruling: those two lists only, for any active lessee whatever their account's role, on a screen they reach.
// A rider-role lessee's home is the rider dashboard, so the lists are here, one block per leased horse. The server
// decides who reads each (GET /horse-ledger/{id}/lessee-medications and /medications-given): a lease that is not
// active, or a list that is switched off, reads nothing and its part is left out.
const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

function leasedHorses(items) {
  const seen = new Map();
  for (const grant of Array.isArray(items) ? items : []) {
    if (!grant || grant.awaiting_agreement) continue;  // a lease not yet in effect reads nothing
    const id = text(grant.horse?.id) || text(grant.horse_id);
    if (id && !seen.has(id)) seen.set(id, text(grant.horse?.name));
  }
  return [...seen].map(([id, name]) => ({ id, name }));
}

const MED_FIELDS = [["Dose", "dosage"], ["Route", "route"], ["How often", "frequency"], ["Prescribed by", "prescribing_vet"]];

function MedicationList({ horseId }) {
  const [state, setState] = useState({ rows: null, failed: false });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    api.get(`/horse-ledger/${encodeURIComponent(horseId)}/lessee-medications`)
      .then(({ data }) => {
        if (!live) return;
        if (!Array.isArray(data?.items)) throw new Error("not a list");
        setState({ rows: data.items, failed: false });
      })
      .catch((err) => {
        if (!live) return;
        const status = err?.response?.status;
        setState({ rows: null, failed: !(status === 403 || status === 404), hidden: status === 403 || status === 404 });
      });
    return () => { live = false; };
  }, [horseId, attempt]);
  if (state.hidden || (!state.rows && !state.failed)) return null;
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2"
             data-testid={`lessee-medication-list-${horseId}`}>
      <h3 className="font-display text-xl">Medications</h3>
      {state.failed && <div className="space-y-2">
        <p className="text-sm" role="status">Medications could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try loading medications again</button>
      </div>}
      {state.rows && state.rows.length === 0 &&
        <p className="text-sm text-equine-inkMuted" role="status">No medications are recorded for this horse.</p>}
      {state.rows && state.rows.length > 0 && <ul className="text-sm divide-y divide-equine-hairline">
        {state.rows.map((m, n) => (
          <li key={text(m?.id) || n} className="py-2 flex flex-wrap gap-x-3" data-testid={`lessee-medication-${text(m?.id) || n}`}>
            <span className="font-medium">{text(m?.name) || "Medication"}</span>
            {MED_FIELDS.map(([name, key]) => text(m?.[key]) &&
              <span key={key}><span className="text-equine-inkMuted">{name}: </span>{text(m[key])}</span>)}
            {Array.isArray(m?.times) && m.times.some(text) &&
              <span><span className="text-equine-inkMuted">Times: </span>{m.times.filter(text).join(", ")}</span>}
            {text(m?.notes) && <p className="basis-full whitespace-pre-wrap"><span className="text-equine-inkMuted">Notes: </span>{text(m.notes)}</p>}
          </li>
        ))}
      </ul>}
    </section>
  );
}

export default function LeasedHorseMedications() {
  const [horses, setHorses] = useState(null);
  useEffect(() => {
    let live = true;
    api.get("/me/leasee-grants")
      .then(({ data }) => { if (live) setHorses(leasedHorses(data?.items)); })
      .catch(() => { if (live) setHorses([]); });  // no lease read: nothing to show
    return () => { live = false; };
  }, []);
  if (!horses || !horses.length) return null;
  return (
    <section className="space-y-4 mb-8" aria-label="Medication for horses you lease" data-testid="leased-horse-medications">
      <h2 className="font-display text-2xl">Medication for horses you lease</h2>
      {horses.map((horse) => (
        <div key={horse.id} className="space-y-3" data-testid={`leased-horse-${horse.id}`}>
          <p className="font-medium">{horse.name || "Leased horse"}</p>
          <MedicationList horseId={horse.id} />
          <MedicationsGiven horseId={horse.id} />
        </div>
      ))}
    </section>
  );
}
