import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { operationError, useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-38-R011 B2: care observations from barn walk notes. Each one is only a proposal until a care
// editor for the horse records it on the daily checks; sending one records nothing.
const STATUS = {
  pending: "Sent. Waiting for a care editor; nothing is on the horse's care log yet.",
  recorded: "Recorded by a care editor on the horse's daily checks.",
  dismissed: "Dismissed by a care editor.",
};

export default function BarnWalkCarePanel({ jobId }) {
  const [view, setView] = useState(null);
  const [horses, setHorses] = useState([]);
  const [error, setError] = useState("");
  const scope = useOperationalContext(() => { setView(null); setHorses([]); setError(""); });
  const load = async () => {
    const current = scope.capture(); setError("");
    try {
      const [draft, options] = await Promise.all([
        api.get(`/ai/barn-walk/jobs/${encodeURIComponent(jobId)}/observations`, scope.requestConfig),
        api.get("/horses", scope.requestConfig)]);
      if (!current()) return;
      setView(draft.data); setHorses(Array.isArray(options.data) ? options.data : []);
    } catch (failure) { if (current()) setError(operationError(failure)); }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (jobId) load(); }, [jobId]);
  if (!jobId || scope.locked) return null;
  return <section className="my-4 rounded-lg border border-equine-cloud bg-white p-3 text-equine-ink" aria-label="Care observations from the walk">
    <h3 className="font-semibold">Care observations from the walk</h3>
    <p className="text-sm">Choose the horse for each one and send it to a care editor (a barn manager or admin). It reaches the horse's care log only when they record it. Sending one does not complete a task or change a care plan.</p>
    {error && <p role="alert">{error}</p>}
    {view && !view.observations?.length && <p>No care observations were found in these notes.</p>}
    {view?.observations?.map(item => <Observation key={item.candidate_id} view={view} item={item} horses={horses} scope={scope} onSent={load} />)}
  </section>;
}

function Observation({ view, item, horses, scope, onSent }) {
  const [horseId, setHorseId] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const proposal = item.proposal;
  const send = async () => {
    if (busy) return;
    const current = scope.capture(); setBusy(true); setError("");
    try {
      await api.post("/ai/barn-walk/proposals", { job_id: view.job_id, candidate_id: item.candidate_id, horse_id: horseId,
        expected_output_version: view.output_version, confirm_exact_item: true }, scope.requestConfig);
      if (current()) { setChecked(false); onSent(); }
    } catch (failure) { if (current()) setError(operationError(failure)); }
    finally { if (current()) setBusy(false); }
  };
  return <article className="mt-3 border rounded p-3" aria-label={`Observation: ${item.source_quote}`}>
    <blockquote className="my-2">{item.source_quote}</blockquote>
    {proposal ? <p role="status">
      {proposal.horse_name ? `${proposal.horse_name}: ` : ""}{STATUS[proposal.status] || proposal.status}
      {proposal.status === "dismissed" && proposal.dismissed?.reason ? ` Reason: ${proposal.dismissed.reason}` : ""}
    </p> : <>
      <p className="text-sm">Suggested name: {item.horse_name || "Not identified"}. Confirm the horse yourself.</p>
      <label className="block mt-2">Horse for this observation<select aria-label={`Horse for ${item.source_quote}`} className="input-field block w-full"
        value={horseId} onChange={e => { setHorseId(e.target.value); setChecked(false); }}>
        <option value="">Select a horse</option>{horses.map(h => <option key={h.id} value={h.id}>{h.barn_name || h.name}</option>)}
      </select></label>
      {horseId && <label className="flex items-start gap-2 mt-2"><input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)} />
        I checked this exact passage and the horse. Send it to a care editor to record or dismiss.</label>}
      <button type="button" className="btn-secondary mt-2" disabled={!horseId || !checked || busy} onClick={send}>Send to a care editor</button>
    </>}
    {error && <p role="alert">{error}</p>}
  </article>;
}
