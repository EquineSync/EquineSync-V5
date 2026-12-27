/**
 * AdminAuditLogDrawer — full audit row with scrubbed metadata.
 *
 * Read-only. Opaque `al_*` ref routing. Cross-surface ref shown when
 * the server resolved the row's resource_type into a known Admin entity.
 */
import React, { useEffect, useState } from "react";
import { X, History } from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import UserStatusBadge from "./UserStatusBadge";
import useAdminPanelFocus, { focusRecordOpener } from "./useAdminPanelFocus";
import AdminDialog, { AdminDialogTitle, CLOSE_TARGET } from "./AdminDialog";

// FF-43-R004 PR 4: what allowed an action, by kind (core/audit.py AUTHORITY_KINDS). A kind not named here reads as sent.
const AUTHORITY_NAMES = {
  barn_role: "Barn role", platform_role: "Platform role", delegation: "Delegation", guardian_link: "Guardian link",
  break_glass: "Emergency access", assist_case: "Assist case", provider_grant: "Provider grant",
  trainer_link: "Trainer link", self: "Own record",
};

const joined = (...parts) => parts.filter((part) => part !== undefined && part !== null && part !== "").join(" · ");

function referenceText(ref) {
  return joined(
    ref.resource_type,
    ref.resource?.admin_ref,
    Array.isArray(ref.fields) && ref.fields.length ? `Fields: ${ref.fields.join(", ")}` : null,
    Number.isInteger(ref.version) ? `Version ${ref.version}` : null,
  );
}

function ContextLine({ label, testId, children }) {
  return (
    <div data-testid={testId}>
      <span className="text-equinesync-graphite/70">{label}</span>{" "}
      <span className="text-equinesync-graphite break-all">{children}</span>
    </div>
  );
}

// The row's typed context, as the portal detail serves it with IDENTITY_FEATURES=audit_context on. With the switch
// off the server sends neither field and nothing here shows.
function AuditContext({ context, invalid }) {
  const { operator, authority, reason, before, after } = context || {};
  return (
    <section data-testid="admin-audit-log-drawer-context">
      <div className="text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">Context</div>
      <div className="rounded-lg bg-equinesync-frost p-3 text-[14px] grid grid-cols-1 gap-1">
        {invalid && <ContextLine label="Context not recorded:" testId="admin-audit-context-invalid">{invalid}</ContextLine>}
        {operator && (
          <ContextLine label="Operator:" testId="admin-audit-context-operator">
            {joined(operator.user_id, operator.role, operator.platform_role)}
          </ContextLine>
        )}
        {operator?.on_behalf_of && (
          <ContextLine label="On behalf of:" testId="admin-audit-context-on-behalf-of">
            {joined(operator.on_behalf_of.kind, operator.on_behalf_of.id)}
          </ContextLine>
        )}
        {authority && (
          <ContextLine label="Authority:" testId="admin-audit-context-authority">
            {joined(AUTHORITY_NAMES[authority.kind] || authority.kind, authority.ref)}
          </ContextLine>
        )}
        {reason?.text && <ContextLine label="Reason:" testId="admin-audit-context-reason">{reason.text}</ContextLine>}
        {before && <ContextLine label="Before:" testId="admin-audit-context-before">{referenceText(before)}</ContextLine>}
        {after && <ContextLine label="After:" testId="admin-audit-context-after">{referenceText(after)}</ContextLine>}
        {context?.correlation_id && (
          <ContextLine label="Correlation id:" testId="admin-audit-context-correlation">
            <span className="font-mono">{context.correlation_id}</span>
          </ContextLine>
        )}
      </div>
    </section>
  );
}

const formatTs = (iso) => {
  if (!iso) return "—";
  try { return parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }); }
  catch { return iso; }
};

export default function AdminAuditLogDrawer({ auditRef, open, onClose }) {
  const panelTitle = useAdminPanelFocus(auditRef, { returnFocus: false });
  const [row, setRow] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);

  useEffect(() => {
    if (!open || !auditRef) return;
    let cancelled = false;
    api.get(`/admin/portal/audit-logs/${auditRef}`)
      .then((r) => { if (!cancelled) { setRow(r.data.row); setErr(null); } })
      .catch((e) => { if (!cancelled) setErr(adminReadError(e, "Could not load audit row.")); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [open, auditRef]);

  if (!open) return null;

  return (
    <AdminDialog testId="admin-audit-log-drawer" className="fixed inset-0 z-50 flex" onClose={onClose}
      backdropClassName="flex-1 bg-equinesync-dark/40"
      panelAs="aside" panelClassName="w-full max-w-xl bg-equine-surface border-l border-equinesync-graphite/10 overflow-y-auto"
      initialFocus={() => panelTitle.current} returnFocus={() => focusRecordOpener(auditRef)}>
        <header className="sticky top-0 z-10 bg-equine-surface border-b border-equinesync-graphite/10 px-5 py-4 flex items-start justify-between">
          <div className="min-w-0">
            <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">
              Audit row · read-only
            </div>
            <AdminDialogTitle asChild>
              <div ref={panelTitle} tabIndex={-1} className="mt-0.5 font-display text-lg text-equinesync-graphite font-medium truncate">
                {row?.action || auditRef}
              </div>
            </AdminDialogTitle>
          </div>
          <button type="button" onClick={onClose}
                  className={`${CLOSE_TARGET} text-equinesync-graphite/70 hover:text-equinesync-graphite`}
                  data-testid="admin-audit-log-drawer-close" aria-label="Close">
            <X className="w-4 h-4" />
          </button>
        </header>

        <div className="p-5 space-y-5">
          {loading && (
            <div className="space-y-3" data-testid="admin-audit-log-drawer-loading">
              {[0,1,2].map((i) => <div key={i} className="h-16 bg-equinesync-graphite/5 rounded animate-pulse" />)}
            </div>
          )}
          {err && <div className="text-[14px] text-equinesync-graphite/70" data-testid="admin-audit-log-drawer-error">{err}</div>}

          {row && (
            <>
              <section className="space-y-2 text-[14px]" data-testid="admin-audit-log-drawer-summary">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <History className="w-3 h-3" />Summary
                </div>
                <div className="rounded-lg bg-equinesync-frost p-3 space-y-1">
                  <div><span className="text-equinesync-graphite/70">When:</span> {formatTs(row.ts)}</div>
                  <div><span className="text-equinesync-graphite/70">Action:</span> {row.action}</div>
                  <div><span className="text-equinesync-graphite/70">Actor:</span> {row.actor_email || row.actor_user_id || "—"}</div>
                  <div className="flex items-center gap-2">
                    <span className="text-equinesync-graphite/70">Outcome:</span>
                    {row.outcome ? <UserStatusBadge value={row.outcome} /> : "—"}
                    {row.status_code != null && (
                      <span className="text-equinesync-graphite/70 text-[14px]">· {row.status_code}</span>
                    )}
                  </div>
                  {row.resource && (
                    <div>
                      <span className="text-equinesync-graphite/70">Resource:</span>{" "}
                      <span>{row.resource.kind}</span>
                      {row.resource.admin_ref && (
                        <span className="text-equinesync-graphite/70 font-mono text-[14px]"> · {row.resource.admin_ref}</span>
                      )}
                    </div>
                  )}
                  {row.ip_address && (
                    <div><span className="text-equinesync-graphite/70">IP:</span> {row.ip_address}</div>
                  )}
                </div>
              </section>

              <section data-testid="admin-audit-log-drawer-metadata">
                <div className="text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  Metadata (scrubbed)
                </div>
                {row.metadata && Object.keys(row.metadata).length ? (
                  <div className="rounded-lg bg-equinesync-frost p-3 text-[14px] grid grid-cols-1 gap-1">
                    {Object.entries(row.metadata).map(([k, v]) => (
                      <div key={k}>
                        <span className="text-equinesync-graphite/70">{k}:</span>{" "}
                        <span className="text-equinesync-graphite break-all">
                          {typeof v === "object" ? JSON.stringify(v) : String(v)}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-[14px] text-equinesync-graphite/70">No metadata for this row.</div>
                )}
              </section>

              {(row.context || row.context_invalid) && (
                <AuditContext context={row.context} invalid={row.context_invalid} />
              )}
            </>
          )}
        </div>
    </AdminDialog>
  );
}
