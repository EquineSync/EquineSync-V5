import React, { useEffect, useState } from "react";
import { activeBarn, api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { MedicationsGiven } from "./OwnerCareRecords";
import { OwnerChangeRequests } from "../pages/OwnerCareLedger";

// Founder answer 11, 9 Nov 2026 07:56Z: "an active leasee may see medication list and the medication given list".
// The lead's ruling: those two lists only, for any active lessee whatever their account's role, on a screen they reach.
// A rider-role lessee's home is the rider dashboard, so the lists are here, one block per leased horse. The server
// decides who reads each (GET /horse-ledger/{id}/lessee-medications and /medications-given): a lease that is not
// active, or a list that is switched off, reads nothing and its part is left out. Only a lease at the barn signed into,
// on a horse still at that barn, is listed: any other lease reads nothing here (its lists are read at its own barn).
// The lead's B12 ruling: a rider-role lessee asks for care changes here too, with the same Request a change as the
// owner's horse pages, shown only where the server's services read answers (a lease that grants care requests). The
// owner's horse pages answer a rider-role lessee 404, so the requester's notices open the horse's entry here.
const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);
const LANDED_VISITS = new Set();

function leasedHorses(items, barnId) {
  const seen = new Map();
  for (const grant of Array.isArray(items) ? items : []) {
    if (!grant || grant.awaiting_agreement || grant.held_note) continue;  // not in effect, or held: reads nothing
    if (!barnId || grant.barn_id !== barnId || grant.horse?.barn_id !== barnId) continue;  // another barn's, or moved
    const id = text(grant.horse?.id) || text(grant.horse_id);
    if (id && !seen.has(id)) seen.set(id, text(grant.horse?.name));
  }
  return [...seen].map(([id, name]) => ({ id, name }));
}

const MED_FIELDS = [["Dose", "dosage"], ["Route", "route"], ["How often", "frequency"], ["Prescribed by", "prescribing_vet"]];

function MedicationList({ horseId, horseName }) {
  const [state, setState] = useState({ rows: null, failed: false });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    setState((s) => ({ ...s, retrying: s.failed }));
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
             aria-label={`Medications for ${horseName}`} data-testid={`lessee-medication-list-${horseId}`}>
      <h4 className="font-display text-xl">Medications</h4>
      {state.failed && <div className="space-y-2">
        <p className="text-sm" role="status">Medications could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)} disabled={state.retrying}>
          {state.retrying ? "Loading…" : "Try loading medications again"}</button>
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
  const { user } = useAuth();
  const barnId = activeBarn.get() || user?.barn_id || null;
  const [horses, setHorses] = useState(null);
  const [held, setHeld] = useState([]);
  useEffect(() => {
    let live = true;
    api.get("/me/leasee-grants")
      .then(({ data }) => {
        if (!live) return;
        setHorses(leasedHorses(data?.items, barnId));
        // The lead, 10 Nov 2026: a lease held after the horse changed owners, with who can act.
        setHeld((Array.isArray(data?.items) ? data.items : []).filter((g) => g && g.held_note));
      })
      .catch(() => { if (live) setHorses([]); });  // no lease read: nothing to show
    return () => { live = false; };
  }, [barnId]);
  // A notice about a care request opens #leased-horse-<id>: land on that horse once its entry is shown, once per visit.
  useEffect(() => {
    const hash = window.location.hash;
    if (!horses?.length || !hash.startsWith("#leased-horse-")) return;
    const visit = window.history.state?.key ?? window.location.href;
    if (LANDED_VISITS.has(visit)) return;
    LANDED_VISITS.add(visit);
    document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView?.({ block: "start" });
  }, [horses]);
  const heldNotice = held.length > 0 && (
    <section className="space-y-2 mb-6" aria-label="Leases on hold" data-testid="held-leases">
      {held.map((g) => (
        <p key={g.id} className="text-sm" role="status" data-testid={`held-lease-${g.id}`}>
          <span className="font-medium">{g.horse?.name || "A horse you lease"}:</span> {g.held_note}
        </p>
      ))}
    </section>
  );
  if (!horses || !horses.length) return heldNotice || null;
  return (
    <>
    {heldNotice}
    <section className="space-y-4 mb-8" aria-label="Horses you lease" data-testid="leased-horse-medications">
      <h2 className="font-display text-2xl">Horses you lease</h2>
      {horses.map((horse) => (
        <section key={horse.id} id={`leased-horse-${horse.id}`} className="space-y-3" aria-label={horse.name || "Leased horse"}
                 data-testid={`leased-horse-${horse.id}`}>
          <h3 className="font-display text-xl">{horse.name || "Leased horse"}</h3>
          <MedicationList horseId={horse.id} horseName={horse.name || "this horse"} />
          <MedicationsGiven horseId={horse.id} />
          <OwnerChangeRequests horseId={horse.id} headingLevel={4} />
        </section>
      ))}
    </section>
    </>
  );
}
