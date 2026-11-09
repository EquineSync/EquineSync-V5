// Founder 14b: the durable receipt of a horse identity change request. What was asked (each detail, from and to), why,
// its status, the decision, its date and the explanation. A limited receipt (the person can no longer read the horse)
// shows only what they asked and what came of it.
import React from "react";
import { fmtDate } from "../lib/api";

const text = (value) => (value == null || value === "" ? "blank" : Array.isArray(value) ? value.join(", ") : String(value));
const named = (field) => field.replace(/_/g, " ");
export const STATUS = {
  pending: "Waiting for the owner",
  accepted: "Accepted",
  declined: "Declined",
  withdrawn: "Withdrawn",
  stale: "Not applied: that detail changed after you asked",
};

export default function IdentityRequestReceipt({ row, highlight = false }) {
  const limited = row.access === "ended";
  const changes = (row.fields || []).map((field) => (limited || !row.previous
    ? `${named(field)} to ${text(row.updates?.[field])}`
    : `${named(field)} from ${text(row.previous?.[field])} to ${text(row.updates?.[field])}`));
  return (
    <li className={`border rounded-lg p-3 space-y-1 text-sm ${highlight ? "border-equine-lilac" : "border-equine-hairline"}`}
      data-testid={`identity-receipt-${row.id}`} aria-current={highlight ? "true" : undefined}>
      <p className="font-medium">{row.horse_name || (limited ? "A horse you can no longer open" : "This horse")}</p>
      <p>Change {changes.join("; ")}.</p>
      {row.reason && <p><span className="text-equine-inkMuted">Reason: </span>{row.reason}</p>}
      <p data-testid={`identity-receipt-status-${row.id}`}>
        <span className="text-equine-inkMuted">Status: </span>{STATUS[row.status] || row.status}
        {row.decided_at ? ` · ${fmtDate(row.decided_at)}` : ""}
      </p>
      {!limited && row.decision_note && <p><span className="text-equine-inkMuted">Explanation: </span>{row.decision_note}</p>}
      <p className="text-equine-inkMuted">Asked {fmtDate(row.created_at)} · Request {row.id}</p>
      {limited && <p className="text-equine-inkMuted" data-testid={`identity-receipt-limited-${row.id}`}>You can no longer open this horse, so this shows only your own request and its outcome.</p>}
    </li>
  );
}
