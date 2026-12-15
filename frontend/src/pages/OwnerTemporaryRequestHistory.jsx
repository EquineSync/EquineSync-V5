import React, { useEffect, useState } from "react";
import ReadProblem from "../components/ReadProblem";
import SignInAgain from "../components/SignInAgain";
import useCareRead from "../hooks/useCareRead";
import { readFailure } from "../lib/readFailure";

function DateRange({ label, dates }) {
  if (!dates?.start_date || !dates?.end_date) return null;
  return (
    <p><strong>{label}</strong>{" "}
      <time dateTime={dates.start_date}>{dates.start_date}</time>
      {" to "}
      <time dateTime={dates.end_date}>{dates.end_date}</time>
    </p>
  );
}

function HorseHistory({ horseId }) {
  const [result, setResult] = useState({ state: "loading" });
  const [attempt, setAttempt] = useState(0);
  const read = useCareRead(() => setResult({ state: "refused" }), horseId);
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const { data } = await read(`/horses/${encodeURIComponent(horseId)}/temporary-requests`);
        if (!active) return;
        if (!Array.isArray(data?.items) || data.items.some(row =>
          row?.horse_id !== horseId || !row.id || typeof row.status !== "string" || !row.status)) {
          setResult({ state: "failed" });
          return;
        }
        const rows = data.items.map(row => ({
          id: row.id, status: row.status, requestedDates: row.requested_dates, approvedDates: row.decision?.approved_dates,
        }));
        setResult({ state: "ready", rows });
      } catch (error) {
        if (active) setResult({ state: readFailure(error) });
      }
    }
    load();
    return () => { active = false; };
  }, [read, horseId, attempt]);

  if (result.state === "loading") return <p role="status">Loading request history…</p>;
  if (result.state === "signedOut") return <SignInAgain testid="owner-temporary-history" />;
  if (result.state !== "ready") {
    const retry = () => { setResult({ state: "loading" }); setAttempt(count => count + 1); };
    return <ReadProblem what="Temporary requests" testid="owner-temporary-history" kind={result.state} onRetry={retry} />;
  }
  if (!result.rows.length) return <p>No temporary requests for this horse.</p>;
  return (
    <ul className="divide-y divide-equine-hairline">
      {result.rows.map(row => (
        <li key={row.id} className="space-y-1 py-3">
          <p className="font-semibold">{row.status[0].toUpperCase() + row.status.slice(1).replace(/_/g, " ")}</p>
          <DateRange label="Requested dates" dates={row.requestedDates} />
          <DateRange label="Approved dates" dates={row.approvedDates} />
        </li>
      ))}
    </ul>
  );
}

export default function OwnerTemporaryRequestHistory({ horses }) {
  const [selection, setSelection] = useState("");
  const owned = horses.filter(horse => horse.owned === true);
  if (!owned.length) return null;
  const selectedId = owned.some(horse => horse.id === selection) ? selection : "";
  return (
    <section aria-labelledby="owner-temporary-history-title" className="space-y-3 rounded-xl border border-equine-hairline bg-equine-card p-5">
      <h2 id="owner-temporary-history-title" className="font-display text-2xl">Temporary request history</h2>
      <label className="grid gap-1">Horse
        <select className="rounded border border-equine-hairline p-2" value={selectedId}
          onChange={event => setSelection(event.target.value)}>
          <option value="">Choose a horse</option>
          {owned.map(horse => <option key={horse.id} value={horse.id}>{horse.name || "Horse"}</option>)}
        </select>
      </label>
      {selectedId && <HorseHistory key={selectedId} horseId={selectedId} />}
    </section>
  );
}
