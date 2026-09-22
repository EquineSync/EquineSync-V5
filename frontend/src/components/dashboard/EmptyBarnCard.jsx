// The dashboard's empty state: a successfully loaded barn with no horses.
// This is one of the two surfaces Stead may appear on (FD-2026-09-20-29):
// "dashboard empty state" means loaded, not refreshing, not failed, not
// offline, and nothing pending attention. Any of those and only the plain
// card renders, or nothing at all.
import React from "react";
import { Link } from "react-router-dom";
import Stead from "../stead/Stead";

export function attentionCount(summary) {
  const s = summary || {};
  return Number(s.meds_missed || 0) + Number(s.active_injuries || 0) + Number(s.overdue_invoices || 0)
    + (Array.isArray(s.alerts) ? s.alerts.length : 0);
}

export default function EmptyBarnCard({ summary, summaryFailed = false, refreshing = false }) {
  if (!summary || Number(summary.total_horses ?? 0) !== 0) return null;
  const offline = typeof navigator !== "undefined" && navigator.onLine === false;
  const state = {
    loaded: !summaryFailed,
    error: summaryFailed,
    loading: refreshing,
    offline,
    warning: attentionCount(summary),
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
