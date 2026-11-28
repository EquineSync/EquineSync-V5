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

// Founder 14b: saving, notifying and deciding are separate. A waiting request the owner wasn't told about says so, why,
// and what to do next.
export const NOT_NOTIFIED = "Request saved. The owner has not been notified.";
export const NOT_NOTIFIED_WHY = {
  no_account: "The owner doesn't have an EquineSync account we can reach yet. Ask the barn to invite them, then try again.",
  no_guardian: "The owner is under 18 and no guardian who can decide for them is linked yet. Ask the barn to link their guardian, then try again.",
  owner_inactive: "The owner's EquineSync account isn't active. Ask the barn to reach them, then try again.",
  no_decider: "Nobody who can decide this can be reached yet: there's no owner EquineSync can reach and nobody at the barn who can decide. Ask the barn, then try again.",
  delivery_failed: "The notice couldn't be sent. Try again.",
  never_kept: "We couldn't confirm the owner was told. Try again.",
};
export function NotNotified({ row, onRetry, busy }) {
  const n = row?.notification;
  if (row?.status !== "pending" || n?.state !== "not_notified") return null;
  return (
    <div className="text-sm space-y-1" role="status" data-testid={`identity-not-notified-${row.id}`}>
      <p className="font-medium">{NOT_NOTIFIED}</p>
      <p className="text-equine-inkMuted">{NOT_NOTIFIED_WHY[n.reason] || NOT_NOTIFIED_WHY.delivery_failed}</p>
      {onRetry && <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => onRetry(row)} data-testid={`identity-notify-${row.id}`}>Try notifying again</button>}
    </div>
  );
}

export default function IdentityRequestReceipt({ row, highlight = false, children = null }) {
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
        <span className="text-equine-inkMuted">Status: </span>{row.status === "pending" && row.notification?.via === "profile_manager" ? "Waiting for a decision at the barn" : STATUS[row.status] || row.status}
        {row.decided_at ? ` · ${fmtDate(row.decided_at)}` : ""}
      </p>
      {!limited && row.decision_note && <p><span className="text-equine-inkMuted">Explanation: </span>{row.decision_note}</p>}
      <NotNotified row={row} />
      {row.status === "pending" && row.last_reminded_at && <p className="text-equine-inkMuted" data-testid={`identity-receipt-reminded-${row.id}`}>The barn reminded the owner {fmtDate(row.last_reminded_at)}.</p>}
      {row.status === "pending" && row.notification?.via === "profile_manager" && <p className="text-equine-inkMuted" data-testid={`identity-receipt-via-${row.id}`}>The owner can't be reached in EquineSync, so whoever manages the horse's profile at the barn decides.</p>}
      <p className="text-equine-inkMuted">Asked {fmtDate(row.created_at)} · Request {row.id}</p>
      {limited && <p className="text-equine-inkMuted" data-testid={`identity-receipt-limited-${row.id}`}>You can no longer open this horse, so this shows only your own request and its outcome.</p>}
      {children}
    </li>
  );
}
