import React, { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import useOwnerRequestWithdrawal from "./useOwnerRequestWithdrawal";
import OwnerTemporaryRequestSubmission from "./OwnerTemporaryRequestSubmission";
import ReadProblem from "../components/ReadProblem";
import SignInAgain from "../components/SignInAgain";
import focusIfLost from "../lib/focusIfLost";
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

function Detail({ label, children }) {
  if (!children) return null;
  return <p className="whitespace-pre-line break-words"><strong>{label}</strong>{" "}{children}</p>;
}

const askedFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const instant = value => (Number.isNaN(Date.parse(value)) ? null : new Date(value));

const words = value => (typeof value === "string" ? value.trim() : "");

function providerWords(row) {
  if (!row.provider_user_id) return "";
  return words(row.provider_name) || "The provider named isn't available now.";
}

function afterwardWords(afterward) {
  if (afterward?.mode === "staff_review") return "Staff to review";
  return afterward?.mode === "arrangement" ? words(afterward.arrangement) : "";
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
        kind: row.kind === "care_change" ? "Care change" : "Temporary service",
        askedAt: instant(row.created_at),
        requested: words(row.requested), instructions: words(row.instructions), provider: providerWords(row),
        documents: Array.isArray(row.documents) ? row.documents.map(item =>
          words(item?.title) || "A document that isn't available now") : [],
        afterward: afterwardWords(row.afterward_requested),
        requestedDates: row.requested_dates, approvedDates: row.decision?.approved_dates,
        arrangement: words(row.decision?.approved_arrangement), reason: words(row.decision?.reason),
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
  // A withdrawal refused before anything was written, with the sign-in renewed: its row's button, gone while it
  // sent, is back, and the same press withdraws it. The keyboard goes back to it.
  const renewed = withdrawal.renewed;
  useEffect(() => {
    if (renewed) focusIfLost(document.getElementById(`temporary-request-${renewed.id}-withdraw`));
  }, [renewed]);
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
          <p className="font-semibold">{row.status[0].toUpperCase() + row.status.slice(1).replace(/_/g, " ")}
            {row.endedService && <span data-testid={`temporary-request-${row.id}-ended`}>{" · Ended"}</span>}</p>
          {row.needsCareApproval && (
            <p>Staff sent this change for care approval. If it is approved, the barn records it in the horse's care plan. Nothing here changed the horse's instructions.</p>
          )}
          {row.endedService && (
            <p>This request has ended. Nothing was restored or marked done automatically; check the horse's current instructions and the approved arrangement afterward.</p>
          )}
          <p id={`temporary-request-${row.id}`} className="whitespace-pre-line break-words">
            <strong>{row.kind}</strong>{row.requested && ` ${row.requested}`}
          </p>
          {row.askedAt && <p id={`temporary-request-${row.id}-asked`}><strong>Asked on</strong>{" "}
            <time dateTime={row.askedAt.toISOString()}>{askedFormat.format(row.askedAt)}</time></p>}
          <DateRange label="Requested dates" dates={row.requestedDates} />
          <Detail label="Instructions">{row.instructions}</Detail>
          <Detail label="Provider">{row.provider}</Detail>
          <Detail label="Documents">{row.documents.join("; ")}</Detail>
          <Detail label="Asked for afterward">{row.afterward}</Detail>
          <DateRange label="Approved dates" dates={row.approvedDates} />
          <Detail label="Approved arrangement">{row.arrangement}</Detail>
          <Detail label={row.status === "declined" ? "Reason for declining" : "Staff's reason"}>{row.reason}</Detail>
          {withdrawal.canWithdraw(row) && <button type="button" className="btn-secondary" id={`temporary-request-${row.id}-withdraw`}
            aria-describedby={`temporary-request-${row.id} temporary-request-${row.id}-asked`} onClick={() => withdrawal.withdraw(row)}>Withdraw request</button>}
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
