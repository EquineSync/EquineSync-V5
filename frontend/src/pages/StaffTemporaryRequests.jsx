import React, { useEffect, useRef, useState } from "react";
import StaffTemporaryRequestDecision, { mayDecide } from "./StaffTemporaryRequestDecision";
import ReadProblem from "../components/ReadProblem";
import SignInAgain from "../components/SignInAgain";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";

export default function StaffTemporaryRequests({ horses }) {
  const [horseId, setHorseId] = useState("");
  const [result, setResult] = useState({ state: "closed" });
  const generation = useRef(0);
  const [decisionId, setDecisionId] = useState(null);
  const [careOpen, setCareOpen] = useState(false);
  const [deciding, setDeciding] = useState(false);   // a decision is sending or being read back for the chosen horse
  const { user, barnId, locked, capture, requestConfig } = useOperationalContext();
  const available = horses.filter(horse => horse.barn_id === barnId);
  const selected = available.find(horse => horse.id === horseId);
  const title = useRef(null);
  const careTitle = useRef(null);
  useEffect(() => { if (careOpen) careTitle.current?.focus(); }, [careOpen]);   // the button that opened it goes away

  function closeDecision() {
    setDecisionId(null);
    title.current?.focus();
  }

  function select(id) {
    generation.current += 1;
    setHorseId(id);
    setDecisionId(null);
    setCareOpen(false);
    setResult({ state: "closed" });
  }

  async function load() {
    const current = capture();
    if (!selected || !current() || result.state === "loading") return;
    const attempt = ++generation.current;
    setResult({ state: "loading" });
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(selected.id)}/temporary-requests`, requestConfig);
      if (attempt !== generation.current || !current()) return;
      if (!Array.isArray(data?.items) || data.items.some(row =>
        row?.horse_id !== selected.id || row.barn_id !== barnId || !row.id || !row.status || !row.kind)) {
        setResult({ state: "failed" });
        return;
      }
      const rows = data.items.map(row => ({
        id: row.id, kind: row.kind, status: row.status, horse_id: row.horse_id, barn_id: row.barn_id,
        requested: row.requested, requested_by: row.requested_by, requested_dates: row.requested_dates,
        instructions: row.instructions, afterward_requested: row.afterward_requested, decision: row.decision,
        provider_user_id: row.provider_user_id, provider_name: row.provider_name, documents: row.documents,
      }));
      setResult({ state: "ready", rows });
    } catch (error) {
      if (attempt === generation.current && current()) setResult({ state: readFailure(error) });
    }
  }

  const pending = result.rows?.filter(row => row.kind === "service" && row.status === "pending") || [];
  // A care change is listed only for someone who may decide it: to everyone else it would read as an instruction.
  const careChanges = result.rows?.filter(row => row.kind === "care_change" && mayDecide(user, barnId, selected, row)) || [];
  if (locked || !user?.id || !barnId || !available.length) return null;
  return (
    <section aria-labelledby="staff-service-requests-title" className="mb-6 space-y-3 rounded-xl border border-equine-hairline bg-equine-card p-5">
      <h2 id="staff-service-requests-title" ref={title} tabIndex={-1} className="font-display text-2xl">Temporary Requests</h2>
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1">Horse
          <select value={selected?.id || ""} onChange={event => select(event.target.value)} disabled={deciding} className="input">
            <option value="">Choose a horse</option>
            {available.map(horse => <option key={horse.id} value={horse.id}>{horse.name || "Horse"}</option>)}
          </select>
        </label>
        {(!selected || result.state === "closed") && <button type="button" disabled={!selected} onClick={load}
          className="btn-secondary">View Pending Requests</button>}
        {selected && !decisionId && result.state === "ready" && <button type="button" onClick={load} className="btn-secondary">Refresh Requests</button>}
      </div>
      {selected && (
        <>
          {result.state === "loading" && <p role="status">Loading pending requests…</p>}
          {result.state === "signedOut" && <SignInAgain testid="staff-service-requests" />}
          {(result.state === "failed" || result.state === "refused") && (
            <ReadProblem kind={result.state} what="Temporary requests" testid="staff-service-requests" onRetry={load} />
          )}
          {result.state === "ready" && (pending.length === 0
            ? <p>No pending service requests for this horse.</p>
            : <ul aria-label="Pending service requests" className="divide-y divide-equine-hairline">
                {pending.map(row => (
                  <li key={row.id} className="space-y-1 py-2">
                    <p id={`staff-request-${row.id}`} className="font-semibold">{row.requested}</p>
                    {row.requested_dates?.start_date && row.requested_dates?.end_date && <p id={`staff-request-${row.id}-dates`}>Requested dates{" "}
                      <time dateTime={row.requested_dates.start_date}>{row.requested_dates.start_date}</time>{" to "}
                      <time dateTime={row.requested_dates.end_date}>{row.requested_dates.end_date}</time>
                    </p>}
                    {!decisionId && mayDecide(user, barnId, selected, row) && (
                      <button type="button" className="btn-secondary" aria-describedby={`staff-request-${row.id} staff-request-${row.id}-dates`}
                        onClick={() => setDecisionId(row.id)}>Review Request</button>
                    )}
                  </li>
                ))}
              </ul>)}
          {careChanges.length > 0 && !decisionId && !careOpen && (
            <button type="button" className="btn-secondary" onClick={() => setCareOpen(true)}>View Pending Care Changes</button>
          )}
          {careChanges.length > 0 && careOpen && <div>
            <h3 ref={careTitle} tabIndex={-1} className="font-semibold">Pending Care Changes</h3>
            <ul aria-label="Pending Care Changes" className="divide-y divide-equine-hairline">
              {careChanges.map(row => <li key={row.id} className="space-y-1 py-2">
                {decisionId ? <p className="break-words">{row.requested}</p>
                  : <button type="button" className="btn-secondary break-words text-left" onClick={() => setDecisionId(row.id)}>{row.requested}</button>}
                {row.requested_dates?.start_date && row.requested_dates?.end_date && <p>Requested dates{" "}
                  <time dateTime={row.requested_dates.start_date}>{row.requested_dates.start_date}</time>{" to "}
                  <time dateTime={row.requested_dates.end_date}>{row.requested_dates.end_date}</time>
                </p>}
              </li>)}
            </ul>
          </div>}
          {decisionId && <StaffTemporaryRequestDecision key={JSON.stringify([selected.id, decisionId])}
            horse={selected} requestId={decisionId} row={result.rows?.find(row => row.id === decisionId)}
            readState={result.state} refresh={load} close={closeDecision} onSendingChange={setDeciding} />}
        </>
      )}
    </section>
  );
}
