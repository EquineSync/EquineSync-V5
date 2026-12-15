import React, { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import useOwnerRequestWithdrawal from "./useOwnerRequestWithdrawal";
import OwnerTemporaryRequestSubmission from "./OwnerTemporaryRequestSubmission";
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
  const { user } = useAuth() || {};
  const actorId = user?.id;
  const [result, setResult] = useState({ state: "loading" });
  const [readable, setReadable] = useState(false);
  const sequence = useRef(0);
  const clear = () => {
    sequence.current += 1;
    setReadable(false);
    setResult({ state: "refused" });
  };
  const read = useCareRead(clear, horseId);
  const path = `/horses/${encodeURIComponent(horseId)}/temporary-requests`;
  const load = useCallback(async () => {
    const attempt = ++sequence.current;
    try {
      const { data } = await read(path);
      if (attempt !== sequence.current) return;
      if (!Array.isArray(data?.items) || data.items.some(row =>
        row?.horse_id !== horseId || !row.id || typeof row.status !== "string" || !row.status)) {
        setResult({ state: "failed" });
        return;
      }
      const rows = data.items.map(row => ({
        id: row.id, status: row.status, ownRequest: Boolean(actorId && row.requested_by === actorId),
        requestedDates: row.requested_dates, approvedDates: row.decision?.approved_dates,
        needsCareApproval: row.kind === "care_change" && row.status === "care_approval_needed",
        endedService: row.kind === "service" && row.status === "approved" && row.phase === "ended",
      }));
      setResult({ state: "ready", rows });
      setReadable(true);
      return rows;
    } catch (error) {
      if (attempt !== sequence.current) return;
      const state = readFailure(error);
      if (state !== "failed") setReadable(false);
      setResult({ state });
    }
  }, [read, path, horseId, actorId]);
  const withdrawal = useOwnerRequestWithdrawal(path, load);
  useEffect(() => {
    load();
    return () => { sequence.current += 1; };
  }, [load]);
  return (
    <>
      <HistoryResult result={result} retry={load} withdrawal={withdrawal} />
      {withdrawal.message && <div>
        <p role="status">{withdrawal.message}</p>
        {withdrawal.needsCheck && <button type="button" className="btn-secondary" onClick={withdrawal.refresh}>
          Check withdrawal status
        </button>}
      </div>}
      {readable && <OwnerTemporaryRequestSubmission horseId={horseId} path={path} refreshHistory={load} />}
    </>
  );
}

function HistoryResult({ result, retry, withdrawal }) {
  if (result.state === "loading") return <p role="status">Loading request history…</p>;
  if (result.state === "signedOut") return <SignInAgain testid="owner-temporary-history" />;
  if (result.state !== "ready") {
    return <ReadProblem what="Temporary requests" testid="owner-temporary-history" kind={result.state} onRetry={retry} />;
  }
  if (!result.rows.length) return <p>No temporary requests for this horse.</p>;
  return (
    <ul className="divide-y divide-equine-hairline">
      {result.rows.map(row => (
        <li key={row.id} className="space-y-1 py-3">
          <p className="font-semibold">{row.status[0].toUpperCase() + row.status.slice(1).replace(/_/g, " ")}</p>
          {row.needsCareApproval && (
            <p>Care-instruction changes follow care approval: record this change through the horse's care plan. Nothing here changed the horse's instructions.</p>
          )}
          {row.endedService && (
            <p>This request has ended. Nothing was restored or marked done automatically; check the horse's current instructions and the approved arrangement afterward.</p>
          )}
          <DateRange label="Requested dates" dates={row.requestedDates} />
          <DateRange label="Approved dates" dates={row.approvedDates} />
          {withdrawal.canWithdraw(row) && <button type="button" className="btn-secondary"
            onClick={() => withdrawal.withdraw(row)}>Withdraw request</button>}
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
