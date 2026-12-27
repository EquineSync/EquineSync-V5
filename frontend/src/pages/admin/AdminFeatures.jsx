import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import QualityGatePanel from "../../components/QualityGatePanel";
import AdminTableScroll from "./AdminTableScroll";

// FD-2026-09-09-31 — Features: detailed insight into each feature module's
// function (the RF4 classification) and usability (audited activity in the
// window, the refused or failed share, and the open support tickets that
// name it). Read by every platform role; each read is audited.

const SIGNAL_TONE = {
  healthy: "border border-equinesync-graphite/40 bg-equinesync-frost text-equinesync-graphite",
  failing: "border border-transparent bg-equinesync-action text-equinesync-onAction",
  support_load: "border border-transparent bg-equinesync-lilac/40 text-equinesync-graphite",
  no_activity: "border border-transparent bg-equinesync-graphite/5 text-equinesync-graphite/75",
};

// TW10's launch-readiness evidence lives here rather than on
// /mobile-readiness, which is a barn-facing page: ROLE_GROUPS.integrations
// resolves to ADMIN_ROLES, which is barn-level ("admin", "barn_owner",
// "barn_manager"), so barn owners and managers were reading an engineering
// gate checklist at the bottom of a page they use for document scans and
// offline recovery. This portal is platform-admin only, and this page already
// shows the RF4 classification the gate reports against.
export default function AdminFeatures() {
  const [days, setDays] = useState(30);
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setBusy(true);
    api.get("/admin/portal/assist/features", { params: { days } })
      .then((r) => { if (!cancelled) setReport(r.data); })
      .catch((err) => toast.error(adminReadError(err, "Could not load the feature report.")))
      .finally(() => { if (!cancelled) setBusy(false); });
    return () => { cancelled = true; };
  }, [days]);

  return (
    <div className="space-y-4" data-testid="admin-features-page">
      <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-equinesync-graphite">Features</h1>
          <p className="text-[14px] text-equinesync-graphite/75 mt-1 max-w-3xl">
            What each feature is and how it is holding up: its classification, the audited activity it produced,
            the share that was refused or failed, and the open support tickets that name it.
          </p>
        </div>
        <label className="text-[14px] text-equinesync-graphite/75">
          Window
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} className="ml-2 border border-equinesync-graphite/20 rounded-lg px-2 py-1 text-[14px]" data-testid="features-window">
            {[7, 30, 90].map((d) => <option key={d} value={d}>{d} days</option>)}
          </select>
        </label>
      </div>

      <QualityGatePanel />

      {busy && !report && <div className="text-[14px] text-equinesync-graphite/75">Loading…</div>}
      {report && (
        <div className="rounded-xl border border-equinesync-graphite/15 bg-equine-surface overflow-hidden">
          <div className="px-4 py-2 text-[14px] text-equinesync-graphite/75 border-b border-equinesync-graphite/10" data-testid="features-meta">
            {report.audit_rows_considered} audit entries since {String(report.since).slice(0, 10)} (sample cap {report.audit_sample_cap}).
          </div>
          <AdminTableScroll label="Features table">
            <table className="w-full text-[14px]" data-testid="features-table">
              <thead className="text-left text-[14px] tracking-[0.15em] uppercase text-equinesync-graphite/75">
                <tr>
                  <th className="px-4 py-2">Feature</th>
                  <th className="px-4 py-2">Function</th>
                  <th className="px-4 py-2 text-right">Activity</th>
                  <th className="px-4 py-2 text-right">Failures</th>
                  <th className="px-4 py-2 text-right">Open tickets</th>
                  <th className="px-4 py-2">Signal</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-equinesync-graphite/10">
                {report.features.map((f) => (
                  <tr key={f.feature} data-testid={`feature-row-${f.feature}`}>
                    <td className="px-4 py-2 text-equinesync-graphite">{f.feature}</td>
                    <td className="px-4 py-2 text-equinesync-graphite/75">{f.classification}</td>
                    <td className="px-4 py-2 text-right text-equinesync-graphite/85">{f.activity}</td>
                    <td className="px-4 py-2 text-right text-equinesync-graphite/85">{f.failures}{f.activity ? ` (${Math.round(f.failure_share * 100)}%)` : ""}</td>
                    <td className="px-4 py-2 text-right text-equinesync-graphite/85">{f.open_support_tickets}</td>
                    <td className="px-4 py-2"><span className={`rounded-full px-2 py-0.5 text-[14px] ${SIGNAL_TONE[f.signal] || SIGNAL_TONE.no_activity}`}>{f.signal.replace(/_/g, " ")}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </AdminTableScroll>
        </div>
      )}
    </div>
  );
}
