import React, { useEffect, useState } from "react";
import { Outlet, Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { api } from "../../lib/api";
import { isPlatformAdmin } from "../../lib/permissions";
import AdminSidebar from "./AdminSidebar";
import AdminTopbar from "./AdminTopbar";
import AdminForbidden from "./AdminForbidden";

/**
 * Admin-1 — outer shell for the /admin/* namespace.
 *
 * Gating rules (must match backend require_platform_role):
 *   - Unauthenticated → kick to /login with a redirect-back hint.
 *   - Authenticated but no platform_role → render AdminForbidden (NOT
 *     a generic 404; the user should know exactly why they were blocked
 *     so they don't poke at the route trying to break in).
 *   - Authenticated with platform_role ∈ PLATFORM_ROLES → render the
 *     shell + nested route via <Outlet/>.
 *
 * The shell intentionally does not mount any data layer here — section
 * pages call their own endpoints. This keeps the layout cheap and
 * forces every section to declare its own loading/empty/error states.
 *
 * The one exception (P01-E, decision D-08): the shell polls
 * /admin/portal/health for the audit store's recent failure history and shows
 * it as what it is (Codex N-420-01): a process-local observation with a time,
 * not a switch. Each fail-closed operation checks its own audit write when it
 * runs; a failed health read is an unknown, not an audit failure.
 */
const AUDIT_HEALTH_POLL_MS = 60000;

function useAuditHealth(enabled) {
  const [health, setHealth] = useState({ audit: null, observedAt: null, readFailedAt: null });
  useEffect(() => {
    if (!enabled) return undefined;
    let alive = true;
    const read = async () => {
      try {
        const r = await api.get("/admin/portal/health");
        if (alive) setHealth({ audit: r?.data?.audit || null, observedAt: new Date().toISOString(), readFailedAt: null });
      } catch {
        // Not an audit failure: the health read itself failed. Keep the last
        // observation and say that it is stale.
        if (alive) setHealth((h) => ({ ...h, readFailedAt: new Date().toISOString() }));
      }
    };
    read();
    const t = setInterval(read, AUDIT_HEALTH_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, [enabled]);
  return health;
}

const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString() : "");

export function AuditDegradedBanner({ audit, observedAt = null, readFailedAt = null }) {
  // No observation yet and the read failed: say so; claim nothing about the store.
  if (!audit && readFailedAt) {
    return (
      <div role="status" data-testid="admin-audit-health-unknown"
           className="border-b border-equinesync-graphite/15 bg-equinesync-frost px-6 py-2 text-[12.5px] text-equinesync-graphite/80">
        Audit health unknown: the health read failed at {clock(readFailedAt)}. This says nothing about the audit
        store itself; each fail-closed operation checks its own audit write when it runs.
      </div>
    );
  }
  if (!audit) return null;
  const stale = readFailedAt
    ? ` Last observed ${clock(observedAt)}; the health read has failed since ${clock(readFailedAt)}.`
    : "";
  if (!audit.degraded) {
    if (!readFailedAt) return null;
    return (
      <div role="status" data-testid="admin-audit-health-stale"
           className="border-b border-equinesync-graphite/15 bg-equinesync-frost px-6 py-2 text-[12.5px] text-equinesync-graphite/80">
        Audit health stale: no recent audit failures were observed in this API process as of {clock(observedAt)}, but the
        health read has failed since {clock(readFailedAt)}.
      </div>
    );
  }
  const n = audit.failures_in_window ?? "?";
  const mins = Math.round((audit.window_seconds || 600) / 60);
  return (
    <div
      role="alert"
      data-testid="admin-audit-degraded"
      className="border-b border-equinesync-slate bg-equinesync-slate text-equinesync-frost px-6 py-2 text-[12.5px]"
    >
      <span className="font-medium">Audit failures observed:</span> in this API process,{" "}
      <span data-testid="admin-audit-degraded-count">{n}</span> audit write{n === 1 ? "" : "s"} failed in the last {mins} min
      {audit.last_failure_at ? ` (last at ${clock(audit.last_failure_at)})` : ""}
      {observedAt ? `, observed ${clock(observedAt)}` : ""}.
      Each fail-closed operation (Assist reads; money, messaging and critical actions) still checks its own audit write
      when it runs and is refused only if that write fails; routine reads may have unrecorded audit rows.
      {stale}
      {readFailedAt ? <span data-testid="admin-audit-stale" /> : null}
    </div>
  );
}

export default function AdminLayout() {
  const { user, loading } = useAuth();
  const location = useLocation();
  const health = useAuditHealth(Boolean(user) && isPlatformAdmin(user));

  if (loading) {
    return (
      <div
        className="min-h-screen flex items-center justify-center bg-equinesync-frost"
        data-testid="admin-layout-loading"
      >
        <div className="text-equinesync-graphite/60 text-sm tracking-wide">
          Loading admin portal…
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <Navigate
        to={`/admin/portal/login?redirect=${encodeURIComponent(location.pathname)}`}
        replace
      />
    );
  }

  if (!isPlatformAdmin(user)) {
    return <AdminForbidden user={user} />;
  }

  return (
    <div
      className="min-h-screen flex bg-equinesync-frost text-equinesync-graphite"
      data-testid="admin-layout-shell"
    >
      <AdminSidebar user={user} />
      <div className="flex-1 flex flex-col min-w-0">
        <AdminTopbar user={user} />
        <AuditDegradedBanner audit={health.audit} observedAt={health.observedAt} readFailedAt={health.readFailedAt} />
        <main className="flex-1 overflow-y-auto p-6 md:p-8" data-testid="admin-content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
