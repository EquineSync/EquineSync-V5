import React, { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { send } from "./TrainingEvents";
import { allocationReceiptLabels } from "../lib/eventRiderLabels";

// FF-17 staff panels on the event page: cancel with an impact preview
// (R010), document readiness (R008) and ride-time import (R003). The server
// decides everything; these panels show what it returns and send what the
// person chose, reusing a request id only for the same intended change.

const HOME = "/training-events";

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

const DOWNSTREAM_LABEL = {
  approved_allocations: "approved planning splits recorded",
  not_recorded_in_equinesync: "not recorded in EquineSync — check it yourself",
  never_automatic: "never automatic",
  not_sent: "not sent — tell people through Messages",
};

export function CancelPanel({ event, onChanged, allocationScope }) {
  const [preview, setPreview] = useState(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const review = async () => {
    setError(""); setBusy(true);
    try { setPreview((await api.get(`${HOME}/${event.id}/withdrawal-preview`, allocationScope)).data); }
    catch (err) { setPreview(null); setError(errorText(err, "The impact could not be loaded.")); }
    finally { setBusy(false); }
  };
  const confirm = async () => {
    setError(""); setBusy(true);
    try {
      onChanged(await send(`${event.id}:cancel`, "post", `${HOME}/${event.id}/cancel`, { preview_version: preview.preview_version, reason }));
      setPreview(null);
    } catch (err) {
      const current = err?.response?.data?.detail?.current;
      setError(errorText(err, "The event was not cancelled."));
      if ([401, 403, 404].includes(err?.response?.status) ||
          err?.response?.data?.detail?.code === "cancellation_too_large") setPreview(null);
      else if (current) setPreview(current);
    } finally { setBusy(false); }
  };
  if (event.status === "cancelled") return null;
  if (!preview) return <>
    <button type="button" disabled={busy} onClick={review}>Cancel event</button>
    {error && <p role="alert">{error}</p>}
  </>;
  const receiptLabels = allocationReceiptLabels(preview.shared_allocations || []);
  return (
    <section aria-label="Cancel event" className="border rounded p-3 space-y-2">
      <h3 className="font-semibold">Before you cancel</h3>
      <p>{preview.affected.length} entr{preview.affected.length === 1 ? "y" : "ies"} will be withdrawn ({preview.families} famil{preview.families === 1 ? "y" : "ies"}).
        {preview.show_office_to_contact > 0 && ` Tell the show office about ${preview.show_office_to_contact} confirmed entr${preview.show_office_to_contact === 1 ? "y" : "ies"}.`}</p>
      <ul>{preview.affected.map((row) => (
        <li key={row.entry_id}>{row.rider_name}{row.horse_name ? ` on ${row.horse_name}` : ""} — {row.state}{row.division ? ` · ${row.division}` : ""}</li>
      ))}</ul>
      {allocationScope && preview.shared_allocations?.map(row => <p key={row.allocation_id}>
        <a className="underline" href={HOME + "/" + encodeURIComponent(event.id) + "/costs?allocation=" + encodeURIComponent(row.allocation_id)}>
          {receiptLabels.get(row.allocation_id).label}
        </a>
      </p>)}
      <ul className="text-sm">{Object.entries(preview.downstream).map(([key, value]) => (
        <li key={key}>{key.replace("_", " ")}: {DOWNSTREAM_LABEL[value] || value}</li>
      ))}</ul>
      <label className="block">Reason<input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} /></label>
      {error && <p role="alert">{error}</p>}
      <button type="button" disabled={busy || !reason.trim()} onClick={confirm}>Cancel and withdraw these entries</button>
      <button type="button" onClick={() => { setError(""); setPreview(null); }}>Keep the event</button>
    </section>
  );
}

const READINESS_LABEL = {
  no_horse: "No horse named", horse_unavailable: "Horse no longer at this barn", missing: "Missing",
  uncertain: "No expiry date — check it", expired_for_event: "Expires before the event", needs_review: "Ready to review",
  review_required: "Changed since accepted — review again", accepted: "Accepted", outstanding: "Outstanding",
};

export function ReadinessPanel({ event, staff, onChanged }) {
  const [view, setView] = useState(null);
  const [error, setError] = useState("");
  // Re-read whenever the event changes (entries added or withdrawn, ride times, cancel).
  const load = useCallback(() => {
    api.get(`${HOME}/${event.id}/documents`).then((r) => setView(r.data)).catch((e) => setError(errorText(e, "Readiness could not be loaded.")));
  }, [event.id, event.version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  const accept = async (entry, row) => {
    setError("");
    const version = (event.entries || []).find((e) => e.id === entry.entry_id)?.version;
    try {
      setView(await send(`${entry.entry_id}:doc:${row.key}`, "post", `${HOME}/${event.id}/entries/${entry.entry_id}/documents/${row.key}/accept`,
        { version, document_id: row.document.id }));
    } catch (err) {
      setError(errorText(err, "The document was not accepted."));
      load();
    } finally {
      // Accepting changes the entry's version: refresh the event either way.
      if (onChanged) onChanged();
    }
  };
  if (!view && error) return <p role="alert">{error}</p>;
  if (!view || !(view.requirements || []).length) return null;
  const name = (entryId) => (event.entries || event.my_entries || []).find((e) => e.id === entryId);
  return (
    <section aria-label="Document readiness" className="border rounded p-3">
      <h3 className="font-semibold">Documents</h3>
      {error && <p role="alert">{error}</p>}
      <ul>{view.entries.map((entry) => {
        const who = name(entry.entry_id);
        return (
          <li key={entry.entry_id}>
            {who ? `${who.rider_name}${who.horse_name ? ` on ${who.horse_name}` : ""}` : "Entry"} — {entry.ready ? "Ready" : "Not ready"}
            <ul>{entry.requirements.map((row) => (
              <li key={row.key}>{row.purpose}: {READINESS_LABEL[row.state] || row.state}
                {staff && view.can_review && ["needs_review", "review_required"].includes(row.state) && (
                  <button type="button" onClick={() => accept(entry, row)} aria-label={`Accept ${row.purpose} for ${who?.rider_name || "entry"}`}>Accept</button>
                )}
              </li>
            ))}</ul>
          </li>
        );
      })}</ul>
    </section>
  );
}

export function parseRideTimes(text) {
  // One row per line: rider, horse, division, YYYY-MM-DDTHH:MM, ring. Lines
  // pasted from a spreadsheet are tab separated (names may contain commas);
  // otherwise commas separate. Any extra columns stay with the ring.
  return text.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
    const separator = line.includes("\t") ? "\t" : ",";
    const parts = line.split(separator).map((part) => part.trim());
    const value = (index) => parts[index] || null;
    const ring = parts.slice(4).filter(Boolean).join(separator === "," ? ", " : " ") || null;
    return { rider_name: value(0), horse_name: value(1), division_name: value(2), ride_time: value(3), ring };
  });
}

const ROW_LABEL = { matched: "Matched", unmatched: "No entered pair matches — held", conflicting: "More than one match — held", invalid: "Unreadable — held" };
const matchedRows = (view) => view.rows.filter((r) => r.state === "matched").map((r) => r.row);

export function RideTimesPanel({ event, onApplied }) {
  const [text, setText] = useState("");
  const [source, setSource] = useState({ source_name: "", source_version: "" });
  const [view, setView] = useState(null);
  const [selected, setSelected] = useState([]);
  const [error, setError] = useState("");
  const review = async () => {
    setError("");
    try {
      const result = await send(`${event.id}:ride-import`, "post", `${HOME}/${event.id}/ride-time-imports`, { ...source, rows: parseRideTimes(text) });
      setView(result);
      setSelected(matchedRows(result));
    } catch (err) { setError(errorText(err, "The ride times could not be read.")); }
  };
  const apply = async () => {
    setError("");
    try {
      setView(await send(`${view.id}:apply`, "post", `${HOME}/${event.id}/ride-time-imports/${view.id}/apply`,
        { import_version: view.import_version, rows: selected }));
      onApplied();
    } catch (err) {
      const current = err?.response?.data?.detail?.current;
      setError(errorText(err, "The ride times were not applied."));
      if (current) {
        // Keep only choices that are still matched rows in the current review.
        setView(current);
        setSelected((chosen) => chosen.filter((n) => matchedRows(current).includes(n)));
      }
    }
  };
  const restart = () => { setView(null); setSelected([]); setText(""); setError(""); };
  return (
    <section aria-label="Ride times" className="border rounded p-3 space-y-2">
      <h3 className="font-semibold">Ride times from the show</h3>
      {!view ? (
        <>
          <label className="block">Source<input value={source.source_name} onChange={(e) => setSource((s) => ({ ...s, source_name: e.target.value }))} maxLength={200} /></label>
          <label className="block">Source version<input value={source.source_version} onChange={(e) => setSource((s) => ({ ...s, source_version: e.target.value }))} maxLength={200} /></label>
          <label className="block">Rows (rider, horse, division, YYYY-MM-DDTHH:MM, ring)<textarea value={text} onChange={(e) => setText(e.target.value)} /></label>
          <button type="button" disabled={!text.trim() || !source.source_name.trim() || !source.source_version.trim()} onClick={review}>Review rows</button>
        </>
      ) : (
        <>
          <p>{view.source_name} · {view.source_version} · {view.status === "applied" ? "Applied" : "Under review"}</p>
          <ul>{view.rows.map((row) => {
            const change = view.changes.find((c) => c.row === row.row);
            return (
              <li key={row.row}>
                {row.state === "matched" && view.status !== "applied" && (
                  <input type="checkbox" aria-label={`Apply row ${row.row}`} checked={selected.includes(row.row)}
                    onChange={(e) => setSelected((all) => (e.target.checked ? [...all, row.row] : all.filter((n) => n !== row.row)))} />
                )}
                Row {row.row}: {row.rider_name} · {row.division_name} · {row.ride_time} — {ROW_LABEL[row.state] || row.state}
                {change && ` (was ${change.from.at || "none"}${change.from.source_version ? ` from ${change.from.source_version}` : ""})`}
              </li>
            );
          })}</ul>
          {view.status !== "applied" && <button type="button" disabled={!selected.length} onClick={apply}>Apply selected rows</button>}
          <button type="button" onClick={restart}>Start a new import</button>
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
