/**
 * AdminIntegrationDrawer — Admin-7B read-only integration detail.
 *
 * Pulls /admin/portal/integrations/{slug} for a richer view (recent
 * processing-status summaries, etc.). NO mutation controls.
 */
import React, { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import AdminDialog, { AdminDialogTitle, CLOSE_TARGET } from "./AdminDialog";

const formatTs = (iso) => {
  if (!iso) return "—";
  try {
    return parseDate(iso).toLocaleString("en-US", {
      dateStyle: "medium", timeStyle: "short",
    });
  } catch { return iso; }
};

// A counter the server could not read arrives as null; a genuine zero is 0 (Codex R-417-02).
const Count = ({ value, testid }) =>
  value === null || value === undefined ? (
    <dd data-testid={testid} data-unavailable="true" className="text-equinesync-graphite/70 italic">unavailable</dd>
  ) : (
    <dd data-testid={testid} className="text-equinesync-graphite tabular-nums">{value}</dd>
  );

export default function AdminIntegrationDrawer({ slug, onClose }) {
  const [detail, setDetail] = useState(null);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(true);
  const title = useRef(null);

  useEffect(() => {
    let cancelled = false;
    api.get(`/admin/portal/integrations/${encodeURIComponent(slug)}`)
      .then((r) => {
        if (cancelled) return;
        setDetail(r.data);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setErr(adminReadError(e, "Failed to load integration detail."));
        setLoading(false);
      });
    return () => { cancelled = true; };
  }, [slug]);

  return (
    // Opens on its title, like the record panels, which says what opened.
    <AdminDialog testId="admin-integration-drawer" className="fixed inset-0 z-50 flex justify-end" onClose={onClose}
      backdropClassName="absolute inset-0 bg-equinesync-graphite/40"
      panelClassName="relative w-full max-w-md bg-equine-surface h-full overflow-y-auto shadow-xl"
      initialFocus={() => title.current}>
        <div className="flex items-start justify-between px-6 pt-6 pb-3 border-b border-equinesync-graphite/10">
          <div>
            <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">
              Integration · {slug}
            </div>
            <AdminDialogTitle ref={title} tabIndex={-1} className="font-display text-xl text-equinesync-graphite font-medium mt-1">
              {detail?.label || slug}
            </AdminDialogTitle>
          </div>
          <button
            type="button"
            onClick={onClose}
            data-testid="admin-integration-drawer-close"
            className={`${CLOSE_TARGET} text-equinesync-graphite/70 hover:bg-equinesync-frost`}
            aria-label="Close"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-6 space-y-5">
          {loading && (
            <div className="text-[14px] text-equinesync-graphite/70">Loading…</div>
          )}
          {err && (
            <div
              data-testid="admin-integration-drawer-error"
              className="rounded-lg border border-equinesync-graphite/15 p-4 text-[14px] text-equinesync-graphite/80"
            >
              {err}
            </div>
          )}
          {detail && (
            <>
              <section>
                <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
                  Status
                </div>
                <dl className="mt-3 grid grid-cols-2 gap-y-2 text-[14px]">
                  <dt className="text-equinesync-graphite/70">Configured</dt>
                  <dd className="text-equinesync-graphite">
                    {detail.configured === null || detail.configured === undefined ? "unknown" : detail.configured ? "Yes" : "No"}
                  </dd>
                  <dt className="text-equinesync-graphite/70">Health</dt>
                  <dd className="text-equinesync-graphite" data-testid="integration-detail-health">{detail.status_label}</dd>
                  {detail.observed && (
                    <>
                      <dt className="text-equinesync-graphite/70">Observed</dt>
                      <dd className="text-equinesync-graphite" data-testid="integration-detail-observed">
                        {detail.observed.status === "ok"
                          ? (detail.observed.last_valid_observation_at
                              ? `last valid ${formatTs(detail.observed.last_valid_observation_at)}`
                              : "none recorded")
                          : "unavailable"}
                        {detail.observed.basis ? ` — ${detail.observed.basis}` : ""}
                      </dd>
                    </>
                  )}
                  {detail.last_successful_event_at !== undefined && (
                    <>
                      <dt className="text-equinesync-graphite/70">Last event</dt>
                      <dd className="text-equinesync-graphite tabular-nums">
                        {formatTs(detail.last_successful_event_at)}
                      </dd>
                    </>
                  )}
                  {detail.stale_count !== undefined && (
                    <>
                      <dt className="text-equinesync-graphite/70">Stale / retries</dt>
                      <Count value={detail.stale_count} testid="integration-detail-stale-count" />
                    </>
                  )}
                  {detail.retry_count !== undefined && (
                    <>
                      <dt className="text-equinesync-graphite/70">Retry count</dt>
                      <Count value={detail.retry_count} testid="integration-detail-retry-count" />
                    </>
                  )}
                  {detail.pending_email_count !== undefined && (
                    <>
                      <dt className="text-equinesync-graphite/70">Pending emails</dt>
                      <Count value={detail.pending_email_count} testid="integration-detail-pending-emails" />
                    </>
                  )}
                  {detail.scheduler_enabled !== undefined && (
                    <>
                      <dt className="text-equinesync-graphite/70">Scheduler</dt>
                      <dd className="text-equinesync-graphite">
                        {detail.scheduler_enabled ? "Enabled" : "Disabled"}
                      </dd>
                    </>
                  )}
                </dl>
              </section>

              {Array.isArray(detail.recent_summaries) && detail.recent_summaries.length > 0 && (
                <section data-testid="admin-integration-drawer-recent">
                  <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
                    Recent processing
                  </div>
                  <div className="mt-3 space-y-1.5">
                    {detail.recent_summaries.map((s, i) => (
                      <div key={i} className="flex items-center justify-between text-[14px] text-equinesync-graphite">
                        <span>{s.processing_status}</span>
                        <span className="tabular-nums">{s.count}</span>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              <div className="text-[14px] text-equinesync-graphite/70 pt-2 border-t border-equinesync-graphite/10">
                Read-only view. Operational controls (retry, disable) are
                not exposed in this phase.
              </div>
            </>
          )}
        </div>
    </AdminDialog>
  );
}
