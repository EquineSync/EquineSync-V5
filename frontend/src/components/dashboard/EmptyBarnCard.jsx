// The dashboard's empty state: a successfully loaded barn with no horses.
// This is one of the two surfaces Stead may appear on (FD-2026-09-20-29):
// "dashboard empty state" means loaded, not refreshing, not failed, not
// offline, and nothing pending attention. Any of those and only the plain
// card renders, or nothing at all.
import React from "react";
import { Link } from "react-router-dom";
import Stead from "../stead/Stead";
import useWriteQueueStatus from "../../hooks/useWriteQueueStatus";

// An absent field counts as nothing to attend to. A null (the server's
// "unknown", e.g. overdue invoices while billing is under review) or any other
// value that is not a count is unknown, and unknown is not zero (FF-47-R001):
// the sum becomes NaN, which the policy refuses.
const asCount = (value) => (value === undefined ? 0 : (typeof value === "number" ? value : NaN));

const asList = (value) => (value === undefined ? 0 : (Array.isArray(value) ? value.length : NaN));

export function attentionCount(summary) {
  const s = summary || {};
  const billing = s.billing_summary === undefined ? {}
    : (s.billing_summary && typeof s.billing_summary === "object" ? s.billing_summary : null);
  if (!billing) return NaN;
  return asCount(s.meds_missed) + asCount(s.active_injuries) + asCount(s.overdue_invoices)
    + asCount(s.open_incidents) + asCount(billing.review_required_count) + asCount(billing.aging_review_count)
    + asList(s.alerts);
}

export default function EmptyBarnCard({ summary, summaryFailed = false, refreshing = false }) {
  const writes = useWriteQueueStatus();
  if (!summary || summary.total_horses !== 0) return null;
  const offline = typeof navigator !== "undefined" && navigator.onLine === false;
  const state = {
    loaded: !summaryFailed,
    error: summaryFailed,
    loading: refreshing,
    offline,
    warning: attentionCount(summary),
    // Offline writes not yet saved, refused, or held for review (FF-47-R005).
    unsentWrites: writes.unsent,
    failedWrite: writes.failed,
    heldWrites: writes.held,
  };
  return (
    <div data-testid="dashboard-empty-state" className="mb-8 rounded-2xl border border-equine-graphite/40 bg-equine-soft p-5 flex items-center gap-4">
      <Stead surface="dashboard_empty_state" route="/" state={state} />
      <div>
        <div className="font-display text-xl text-equine-ivory">Your barn is ready for its first horse.</div>
        <div className="text-[13px] text-equine-platinum/70 mt-1">Add a horse to start daily care, feed cards and the barn board.</div>
        <Link to="/horses" className="btn-primary mt-3 inline-flex" data-testid="empty-barn-add-horse">Add a horse</Link>
      </div>
    </div>
  );
}
