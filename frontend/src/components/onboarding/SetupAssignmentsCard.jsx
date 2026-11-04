// FF-05-R010 (founder C86): who has each operational setup step. An assignment is an explicit record and adds no authority:
// the list of people is the server's, of those whose role here already covers setup. Behind the server's
// setup_step_assignment switch: while it is off this shows nothing.
import React, { useCallback, useEffect, useState } from "react";
import { api } from "../../lib/api";
import { useAuth } from "../../context/AuthContext";

export default function SetupAssignmentsCard({ steps = [] }) {
  const { user } = useAuth() || {};
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.get("/onboarding/assignments").then((r) => setData(Array.isArray(r?.data?.steps) ? r.data : null)).catch(() => setData(null)), []);
  useEffect(() => { load(); }, [load]);
  if (!data) return null;
  const change = async (stepId, assignee) => {
    setBusy(true); setError("");
    try {
      const response = assignee ? await api.put(`/onboarding/assignments/${stepId}`, { assignee_user_id: assignee })
        : await api.delete(`/onboarding/assignments/${stepId}`);
      setData(response.data);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(detail?.message || "That didn't save. Try again.");
      await load();
    } finally { setBusy(false); }
  };
  const holder = (stepId) => data.assignments.find((row) => row.step_id === stepId);
  const rows = data.steps.map((id) => ({ id, label: steps.find((step) => step.id === id)?.label })).filter((row) => row.label);
  const mine = rows.filter((row) => holder(row.id)?.assignee_user_id === user?.id);
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 mb-5 space-y-3" data-testid="setup-assignments">
      <div>
        <h2 className="font-display text-2xl">Who has each step</h2>
        <p className="text-sm text-equine-inkMuted">Choose someone whose role already covers setup. This shows who has a step; it doesn't change what they can do.</p>
      </div>
      {mine.length > 0 && <p className="text-sm" data-testid="setup-my-steps">Yours: {mine.map((row) => row.label).join(", ")}</p>}
      <ul className="grid sm:grid-cols-2 gap-3">
        {rows.map((row) => (
          <li key={row.id}>
            <label className="block text-sm"><span>{row.label}</span>
              <select className="w-full border border-equine-hairline rounded-lg px-3 py-2 min-h-11 bg-transparent" disabled={busy}
                value={holder(row.id)?.assignee_user_id || ""} onChange={(e) => change(row.id, e.target.value)} data-testid={`setup-assign-${row.id}`}>
                <option value="">Nobody yet</option>
                {data.people.map((person) => <option key={person.id} value={person.id}>{person.name}</option>)}
              </select>
            </label>
          </li>
        ))}
      </ul>
      {error && <p role="alert" className="text-sm" data-testid="setup-assign-error">{error}</p>}
    </section>
  );
}
