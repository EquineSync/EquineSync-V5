// FF-06-R011: which identity and life-record actions exist for this horse here, who holds each, whether this person
// may do it, and why the others are unavailable. Read from GET /horses/{id}/identity-capabilities, which answers each
// row with the same test its own route uses. A read that failed says so and is never shown as "nothing available".
import React, { useCallback, useEffect, useId, useState } from "react";
import { api } from "../lib/api";

// The server names actions by code; the route it also sends is for builders and never shown.
const ACTION_WORDS = {
  identity_correction: "Correct identity details",
  passport: "Record the passport",
  duplicate_merge: "Merge a duplicate profile",
  ownership_transfer: "Transfer ownership",
  ownership_recorded_by_management: "Record an ownership change",
  life_events: "Record life events",
  breeding_records: "Breeding records",
  material_rights: "Material and image rights",
  milestones: "Milestones",
  qr_identity: "QR identity tags",
};

const wellFormed = (data) => Array.isArray(data?.actions)
  && data.actions.every((row) => row && typeof row.action === "string" && typeof row.available === "boolean");

const standing = (row) => {
  if (!row.available) return row.reason ? `Not available: ${row.reason}` : "Not available.";
  if (row.available_to_you === true) return "You can do this.";
  return row.denial_reason || "Someone else does this.";
};

export default function IdentityCapabilitiesCard({ horseId }) {
  // undefined while loading, null when this person has no answer for this horse (403/404: nothing is shown),
  // "failed" when the read failed, else the rows.
  const [rows, setRows] = useState(undefined);
  const [attempt, setAttempt] = useState(0);
  const titleId = useId();
  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => {
    let live = true;
    setRows(undefined);
    Promise.resolve()
      .then(() => api.get(`/horses/${encodeURIComponent(horseId)}/identity-capabilities`))
      .then((response) => {
        if (!live) return;
        setRows(wellFormed(response?.data) ? response.data.actions : "failed");
      })
      .catch((err) => {
        if (!live) return;
        setRows([403, 404].includes(err?.response?.status) ? null : "failed");
      });
    return () => { live = false; };
  }, [horseId, attempt]);

  if (rows === null) return null;
  let body;
  if (rows === undefined) {
    body = <p role="status" className="text-sm text-equine-inkMuted" data-testid="identity-capabilities-loading">Loading identity actions…</p>;
  } else if (rows === "failed") {
    body = (
      <div className="flex items-center gap-3 flex-wrap text-sm" data-testid="identity-capabilities-failed">
        <p role="status" className="text-equine-ink">Identity actions couldn't be loaded, so this doesn't show what is available.</p>
        <button type="button" className="btn-secondary min-h-11" onClick={retry} data-testid="identity-capabilities-retry">Try Again</button>
      </div>
    );
  } else if (!rows.length) {
    body = <p className="text-sm text-equine-inkMuted" data-testid="identity-capabilities-empty">No identity actions are listed for this horse.</p>;
  } else {
    body = (
      <ul className="divide-y divide-equine-hairline text-sm" data-testid="identity-capabilities-list">
        {rows.map((row) => (
          <li key={row.action} className="py-3" data-testid={`identity-capability-${row.action}`}>
            <p className="text-equine-ink font-medium">{ACTION_WORDS[row.action] || "Another action"}</p>
            {row.who ? <p className="text-equine-inkMuted">Who: {row.who}</p> : null}
            <p className={row.available ? "text-equine-ink" : "text-equine-inkMuted"}
              data-testid={`identity-capability-${row.action}-standing`}>{standing(row)}</p>
          </li>
        ))}
      </ul>
    );
  }
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2"
      data-testid="identity-capabilities" aria-labelledby={titleId}>
      <h2 id={titleId} className="font-display text-2xl text-equine-ink">Identity Actions</h2>
      <p className="text-sm text-equine-inkMuted">What can be recorded about this horse here, who records it, and why anything else isn't available.</p>
      {body}
    </section>
  );
}
