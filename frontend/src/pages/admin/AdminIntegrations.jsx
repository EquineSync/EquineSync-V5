/**
 * AdminIntegrations — Admin-7B read-only integration health page.
 *
 * Lists the 4 static integration slugs (stripe, resend, webhooks,
 * jobs) with safe derived status. Clicking a card opens the detail
 * drawer (also read-only). No retry/disable mutations in this phase.
 *
 * support_admin is server-side blocked from this page (decision 2).
 * Palette: approved Equine-Sync tones only.
 */
import React, { useEffect, useState } from "react";
import {
  Plug, RefreshCcw, AlertOctagon, CheckCircle2, Pause, AlertTriangle,
} from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import AdminIntegrationDrawer from "./AdminIntegrationDrawer";

const STATUS_TONE = {
  healthy: {
    Icon: CheckCircle2,
    cls: "bg-equinesync-lilac/15 text-equinesync-slate",
    label: "Healthy",
  },
  attention: {
    Icon: AlertTriangle,
    cls: "bg-equinesync-graphite/10 text-equinesync-graphite",
    label: "Attention",
  },
  not_configured: {
    Icon: Pause,
    cls: "bg-equinesync-frost text-equinesync-graphite/70",
    label: "Not configured",
  },
  disabled: {
    Icon: Pause,
    cls: "bg-equinesync-frost text-equinesync-graphite/70",
    label: "Disabled",
  },
  // ADM-009 / P01-G: what the portal could not read is unavailable, not healthy;
  // a key or flag with nothing observed behind it is configured but unobserved.
  unavailable: {
    Icon: AlertOctagon,
    cls: "bg-equinesync-graphite/10 text-equinesync-graphite",
    label: "Unavailable",
  },
  configured_unobserved: {
    Icon: AlertTriangle,
    cls: "bg-equinesync-frost text-equinesync-graphite/70",
    label: "Configured, unobserved",
  },
};

// A counter the server could not read arrives as null; a genuine zero is 0 (Codex R-417-02).
const Count = ({ value, testid }) =>
  value === null || value === undefined ? (
    <dd data-testid={testid} data-unavailable="true" className="text-equinesync-graphite/70 italic">unavailable</dd>
  ) : (
    <dd data-testid={testid} className="text-equinesync-graphite tabular-nums">{value}</dd>
  );

const observedText = (row) => {
  const o = row?.observed;
  if (!o) return null;
  if (o.status !== "ok") return `unavailable${o.unavailable?.length ? ` (${o.unavailable.join(", ")})` : ""}`;
  return o.last_valid_observation_at ? `last valid ${formatTs(o.last_valid_observation_at)}` : "none recorded";
};

const StatusPill = ({ status }) => {
  const tone = STATUS_TONE[status] || STATUS_TONE.attention;
  const { Icon } = tone;
  return (
    <span
      data-testid={`integration-status-${status}`}
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[14px] tracking-[0.18em] uppercase ${tone.cls}`}
    >
      <Icon className="w-3 h-3" />
      {tone.label}
    </span>
  );
};

const formatTs = (iso) => {
  if (!iso) return "—";
  try {
    return parseDate(iso).toLocaleString("en-US", {
      dateStyle: "medium", timeStyle: "short",
    });
  } catch { return iso; }
};

const Card = ({ row, onOpen }) => (
  <button
    type="button"
    onClick={() => onOpen(row)}
    data-testid={`admin-integration-card-${row.slug}`}
    className="text-left rounded-2xl border border-equinesync-graphite/10 bg-equine-surface p-6 hover:border-equinesync-graphite/25 transition-colors w-full"
  >
    <div className="flex items-start justify-between">
      <div>
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
          {row.slug}
        </div>
        <h2 className="mt-2 font-display text-xl text-equinesync-graphite font-medium">
          {row.label}
        </h2>
      </div>
      <StatusPill status={row.status_label} />
    </div>
    <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 text-[14px]">
      <dt className="text-equinesync-graphite/70">Configured</dt>
      <dd
        data-testid={`integration-${row.slug}-configured`}
        className="text-equinesync-graphite"
      >
        {row.configured === null || row.configured === undefined ? "unknown" : row.configured ? "Yes" : "No"}
      </dd>
      {row.observed && (
        <>
          <dt className="text-equinesync-graphite/70">Observed</dt>
          <dd data-testid={`integration-${row.slug}-observed`} className="text-equinesync-graphite">
            {observedText(row)}
          </dd>
        </>
      )}
      {row.last_successful_event_at !== undefined && (
        <>
          <dt className="text-equinesync-graphite/70">Last event</dt>
          <dd className="text-equinesync-graphite tabular-nums">
            {formatTs(row.last_successful_event_at)}
          </dd>
        </>
      )}
      {row.stale_count !== undefined && (
        <>
          <dt className="text-equinesync-graphite/70">Stale / retries</dt>
          <Count value={row.stale_count} testid={`integration-${row.slug}-stale-count`} />
        </>
      )}
      {row.pending_email_count !== undefined && (
        <>
          <dt className="text-equinesync-graphite/70">Pending emails</dt>
          <Count value={row.pending_email_count} testid={`integration-${row.slug}-pending-emails`} />
        </>
      )}
      {row.scheduler_enabled !== undefined && (
        <>
          <dt className="text-equinesync-graphite/70">Scheduler</dt>
          <dd className="text-equinesync-graphite">
            {row.scheduler_enabled ? "Enabled" : "Disabled"}
          </dd>
        </>
      )}
    </dl>
  </button>
);

export default function AdminIntegrations() {
  const [items, setItems] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [openSlug, setOpenSlug] = useState(null);

  useEffect(() => {
    let cancelled = false;
    api.get(`/admin/portal/integrations`)
      .then((r) => {
        if (cancelled) return;
        setItems(r.data.items);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setErr(adminReadError(e, "Failed to load integrations."));
        setLoading(false);
      });
    return () => { cancelled = true; };
  }, [reloadKey]);

  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-integrations-page">
      <div className="mb-6 flex items-end justify-between flex-wrap gap-3">
        <div>
          <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
            Admin Portal · Integrations
          </div>
          <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">
            Integrations
          </h1>
          <p className="mt-2 text-[14px] text-equinesync-graphite/70 max-w-2xl">
            Read-only operational visibility into connected services. No
            retry, disable, or mutation controls in this phase.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setReloadKey((k) => k + 1)}
          data-testid="admin-integrations-refresh"
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 text-[14px] text-equinesync-graphite hover:bg-equinesync-frost"
        >
          <RefreshCcw className="w-3.5 h-3.5" /> Refresh
        </button>
      </div>

      {err && (
        <div
          data-testid="admin-integrations-error"
          className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
        >
          <span className="inline-flex items-center gap-2">
            <AlertOctagon className="w-3.5 h-3.5" /> {err}
          </span>
        </div>
      )}

      {loading ? (
        <div
          className="rounded-2xl border border-equinesync-graphite/10 bg-equine-surface p-10 text-center text-[14px] text-equinesync-graphite/70"
          data-testid="admin-integrations-loading"
        >
          Loading integrations…
        </div>
      ) : (items && items.length === 0) ? (
        <div
          className="rounded-2xl border border-equinesync-graphite/10 bg-equine-surface p-10 text-center text-[14px] text-equinesync-graphite/70"
          data-testid="admin-integrations-empty"
        >
          <Plug className="w-5 h-5 mx-auto mb-3 text-equinesync-slate" />
          No integrations available.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {(items || []).map((row) => (
            <Card key={row.slug} row={row} onOpen={(r) => setOpenSlug(r.slug)} />
          ))}
        </div>
      )}

      {openSlug && (
        <AdminIntegrationDrawer
          slug={openSlug}
          onClose={() => setOpenSlug(null)}
        />
      )}
    </div>
  );
}
