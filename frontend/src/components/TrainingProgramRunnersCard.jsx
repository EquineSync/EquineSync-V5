// Founder C47: only trainers, and barn owners or managers who run a training program here, can message a rider
// under 18. Barn management records who runs one: the barn owner for themselves and for managers and admins, a
// barn admin for managers. A manager never changes their own.
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";

const ROLE = { barn_owner: "Barn owner", barn_manager: "Barn manager", admin: "Barn admin" };

export default function TrainingProgramRunnersCard({ className = "" }) {
  const [people, setPeople] = useState(null);
  const [busy, setBusy] = useState(null);
  const load = useCallback(() => api.get("/staff/training-program-runners")
    .then(r => setPeople(r.data?.people || [])).catch(() => setPeople(null)), []);
  useEffect(() => { load(); }, [load]);
  const change = async (person, on) => {
    setBusy(person.user_id);
    try {
      await api.put(`/staff/training-program-runners/${encodeURIComponent(person.user_id)}`, { on, version: person.version });
      toast.success(on ? `${person.name} can now message riders under 18.` : `${person.name} can no longer message riders under 18.`);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "This could not be changed. Refresh and try again.");
    } finally { setBusy(null); load(); }
  };
  if (!people) return null;
  return (
    <Card className={className} data-testid="training-program-runners-card">
      <div className="label-eyebrow mb-1">Messaging riders under 18</div>
      <h3 className="font-display text-2xl text-equine-ivory">Runs a training program</h3>
      <p className="text-[13px] text-equine-platinum/70 mt-1 max-w-2xl">
        Only trainers, and barn owners or managers who run a training program here, can message a rider under 18.
        Everyone else messages the rider's guardian. Turn this on for each owner or manager who runs a program.
      </p>
      <ul className="mt-3 space-y-1.5">
        {people.map(person => (
          <li key={person.user_id} className="flex items-center justify-between gap-3 text-[13px]" data-testid={`training-program-runner-${person.user_id}`}>
            <span>{person.name} · {ROLE[person.role] || person.role}{person.has_active_program ? " · has an active training program" : ""}</span>
            <label className="inline-flex items-center gap-2 min-h-[44px]" title={person.can_change ? "" : "Only the barn owner (or an admin, for a manager) changes this."}>
              <input type="checkbox" checked={person.on} disabled={!person.can_change || busy === person.user_id}
                onChange={event => change(person, event.target.checked)} data-testid={`training-program-runner-toggle-${person.user_id}`}
                aria-label={`${person.name} runs a training program`} />
              Runs a training program
            </label>
          </li>
        ))}
      </ul>
    </Card>
  );
}
