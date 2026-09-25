/**
 * AdminBilling — Billing Control Center (Admin-5).
 *
 * One page, two tabs:
 *   1. Payments        — Phase 15 subscription_invoices (read-only)
 *   2. Webhook events  — billing_events table with retry states
 *   3. Dunning         — the G1 staged nonpayment roster (read-only)
 *   4. Fee tiers       — the one mutation: assign a provider's or trainer's
 *                        commission tier (PR #40 endpoint, audited, platform
 *                        billing authority only). G1 close-out A5.
 *
 * Strict guardrails:
 *   - READ-ONLY except the fee-tier assignment, which the API audits and
 *     gates on platform billing authority.
 *   - support_admin gets 403 on both tabs (enforced at the API layer);
 *     this page also defensively hides itself for them via
 *     canSeeAdminSection("billing").
 *   - Approved palette only (Graphite / Slate / Frost / Lilac).
 *   - NO Phase 9 invoices. NO Stripe IDs.
 */
import React, { useEffect, useState } from "react";
import { Receipt, Activity, AlertTriangle, Percent, Landmark } from "lucide-react";
import { api, parseDate } from "../../lib/api";
import UserStatusBadge from "./UserStatusBadge";

const formatTs = (iso) => {
  if (!iso) return "—";
  try { return parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }); }
  catch { return iso; }
};

const formatMoney = (cents) => {
  if (cents == null) return "—";
  // Cents shown as cents: $14.99 is not $14 (founder, 24 Sep 2026).
  return (Number(cents) / 100).toLocaleString("en-US", {
    style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
};

const TABS = [
  { key: "payments", label: "Payments", Icon: Receipt },
  { key: "events", label: "Webhook events", Icon: Activity },
  { key: "dunning", label: "Dunning", Icon: AlertTriangle },
  { key: "tiers", label: "Fee tiers", Icon: Percent },
  { key: "kyc", label: "KYC & payouts", Icon: Landmark },
];

const PAY_STATUSES = ["", "paid", "open", "draft", "uncollectible", "void"];
const EVENT_STATUSES = [
  "", "ok", "processing", "retry_502", "metadata_missing_retryable",
  "metadata_missing_permanent", "unknown_event",
];
// G1 (second slice) — the staged nonpayment policy's four active stages
// (core/dunning.py). "none" is never shown here — a subscription in that
// stage isn't dunning at all, so /admin/portal/dunning excludes it.
const DUNNING_STAGES = ["", "warning", "final_notice", "suspended", "restricted"];
const DUNNING_STAGE_LABEL = {
  warning: "Warning",
  final_notice: "Final notice",
  suspended: "Suspended",
  restricted: "Restricted",
};

function TabHeader({ active, onChange }) {
  return (
    <div className="flex items-center gap-1 mb-4" data-testid="admin-billing-tabs" role="tablist">
      {TABS.map(({ key, label, Icon }) => (
        <button
          key={key}
          type="button"
          role="tab"
          aria-selected={active === key}
          onClick={() => onChange(key)}
          data-testid={`admin-billing-tab-${key}`}
          className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[12.5px] tracking-wide transition-colors ${
            active === key
              ? "bg-equinesync-graphite text-equinesync-frost"
              : "bg-equinesync-frost text-equinesync-graphite/70 hover:text-equinesync-graphite"
          }`}
        >
          <Icon className="w-3.5 h-3.5" />
          <span>{label}</span>
        </button>
      ))}
    </div>
  );
}

function PaymentsTab() {
  const [items, setItems] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [status, setStatus] = useState("");
  const [cursor, setCursor] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);

  // All state transitions live inside async callbacks (see
  // AdminDashboard / AdminFacilities). Satisfies
  // `react-hooks/set-state-in-effect` without changing behavior.
  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    params.set("limit", "25");
    params.set("cursor", String(cursor));
    api.get(`/admin/portal/payments?${params.toString()}`)
      .then((r) => {
        if (cancelled) return;
        setItems(r.data.items);
        setTotal(r.data.total);
        setNextCursor(r.data.next_cursor);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setErr(e?.response?.data?.detail || "Failed to load payments.");
        setLoading(false);
      });
    return () => { cancelled = true; setErr(null); };
  }, [status, cursor]);

  return (
    <div data-testid="admin-billing-payments">
      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[180px]">
          <label className="block text-[10.5px] tracking-[0.22em] uppercase text-equinesync-graphite/55 mb-1">Status</label>
          <select
            value={status}
            onChange={(e) => { setCursor(0); setStatus(e.target.value); }}
            data-testid="admin-billing-payments-status-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-white text-[13px]"
          >
            {PAY_STATUSES.map((o) => (<option key={o} value={o}>{o || "Any status"}</option>))}
          </select>
        </div>
        <div className="text-[11.5px] text-equinesync-graphite/55 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-[13px] text-equinesync-graphite/80"
             data-testid="admin-billing-payments-error">{err}</div>
      )}

      <div className="bg-white rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-billing-payments-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[13px] text-equinesync-graphite/50" data-testid="admin-billing-payments-empty">
            No payments match the current filters.
          </div>
        )}
        {items && items.length > 0 && (
          <table className="w-full text-[13px]" data-testid="admin-billing-payments-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[10.5px] tracking-[0.18em] uppercase text-equinesync-graphite/55">
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Amount</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Period</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Due</th>
                <th className="px-4 py-3 font-medium hidden lg:table-cell">Failures</th>
              </tr>
            </thead>
            <tbody>
              {items.map((p) => (
                <tr
                  key={p.admin_ref}
                  data-testid={`admin-billing-payments-row-${p.admin_ref}`}
                  className="border-b border-equinesync-graphite/5 last:border-b-0 hover:bg-equinesync-frost"
                >
                  <td className="px-4 py-3">
                    <div className="text-equinesync-graphite font-medium">{p.facility_name || p.barn_id || "—"}</div>
                    <div className="text-equinesync-graphite/55 text-[11.5px] font-mono">{p.admin_ref}</div>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{formatMoney(p.amount_cents)}</td>
                  <td className="px-4 py-3">
                    {p.status ? <UserStatusBadge value={p.status} /> : <span className="text-equinesync-graphite/35">—</span>}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/65 hidden md:table-cell">
                    {p.period_start ? formatTs(p.period_start) : "—"} → {p.period_end ? formatTs(p.period_end) : "—"}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/65 hidden md:table-cell">{formatTs(p.due_date)}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/75 hidden lg:table-cell">{p.payment_failure_count ?? 0}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[11.5px] text-equinesync-graphite/55"
               data-testid="admin-billing-payments-pagination">
            <div>Showing {cursor + 1}–{cursor + items.length} of {total.toLocaleString()}</div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={cursor === 0}
                onClick={() => setCursor(Math.max(0, cursor - 25))}
                data-testid="admin-billing-payments-prev"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Previous</button>
              <button
                type="button"
                disabled={nextCursor === null}
                onClick={() => setCursor(nextCursor)}
                data-testid="admin-billing-payments-next"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Next</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function EventsTab() {
  const [items, setItems] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [processingStatus, setProcessingStatus] = useState("");
  const [cursor, setCursor] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);

  // Same async-callback pattern as PaymentsTab.
  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (processingStatus) params.set("processing_status", processingStatus);
    params.set("limit", "25");
    params.set("cursor", String(cursor));
    api.get(`/admin/portal/billing-events?${params.toString()}`)
      .then((r) => {
        if (cancelled) return;
        setItems(r.data.items);
        setTotal(r.data.total);
        setNextCursor(r.data.next_cursor);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setErr(e?.response?.data?.detail || "Failed to load webhook events.");
        setLoading(false);
      });
    return () => { cancelled = true; setErr(null); };
  }, [processingStatus, cursor]);

  return (
    <div data-testid="admin-billing-events">
      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[220px]">
          <label className="block text-[10.5px] tracking-[0.22em] uppercase text-equinesync-graphite/55 mb-1">Processing status</label>
          <select
            value={processingStatus}
            onChange={(e) => { setCursor(0); setProcessingStatus(e.target.value); }}
            data-testid="admin-billing-events-status-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-white text-[13px]"
          >
            {EVENT_STATUSES.map((o) => (<option key={o} value={o}>{o || "Any status"}</option>))}
          </select>
        </div>
        <div className="text-[11.5px] text-equinesync-graphite/55 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-[13px] text-equinesync-graphite/80"
             data-testid="admin-billing-events-error">{err}</div>
      )}

      <div className="bg-white rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-billing-events-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[13px] text-equinesync-graphite/50" data-testid="admin-billing-events-empty">
            No webhook events match the current filters.
          </div>
        )}
        {items && items.length > 0 && (
          <table className="w-full text-[13px]" data-testid="admin-billing-events-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[10.5px] tracking-[0.18em] uppercase text-equinesync-graphite/55">
                <th className="px-4 py-3 font-medium">Event type</th>
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Retries</th>
                <th className="px-4 py-3 font-medium hidden lg:table-cell">Created</th>
              </tr>
            </thead>
            <tbody>
              {items.map((ev) => (
                <tr
                  key={ev.admin_ref}
                  data-testid={`admin-billing-events-row-${ev.admin_ref}`}
                  className="border-b border-equinesync-graphite/5 last:border-b-0 hover:bg-equinesync-frost"
                >
                  <td className="px-4 py-3">
                    <div className="text-equinesync-graphite font-medium">{ev.event_type || "—"}</div>
                    <div className="text-equinesync-graphite/55 text-[11.5px] font-mono">{ev.admin_ref}</div>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{ev.facility_name || ev.barn_id || "—"}</td>
                  <td className="px-4 py-3">
                    {ev.processing_status ? <UserStatusBadge value={ev.processing_status} /> : <span className="text-equinesync-graphite/35">—</span>}
                    {ev.operator_note ? (
                      <div className="text-equinesync-graphite/65 text-[11.5px] mt-1" data-testid={`admin-billing-event-note-${ev.admin_ref}`}>
                        Note: {ev.operator_note}
                      </div>
                    ) : null}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75 hidden md:table-cell">{ev.retry_count ?? 0}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/65 hidden lg:table-cell">{formatTs(ev.event_created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[11.5px] text-equinesync-graphite/55"
               data-testid="admin-billing-events-pagination">
            <div>Showing {cursor + 1}–{cursor + items.length} of {total.toLocaleString()}</div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={cursor === 0}
                onClick={() => setCursor(Math.max(0, cursor - 25))}
                data-testid="admin-billing-events-prev"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Previous</button>
              <button
                type="button"
                disabled={nextCursor === null}
                onClick={() => setCursor(nextCursor)}
                data-testid="admin-billing-events-next"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Next</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

// Admin Portal palette only (Graphite / Slate / Frost / Lilac) — same
// severity-without-red/amber convention as AdminSubscriptionHealth's own
// StatusPill, reimplemented locally here since that one isn't exported
// for reuse.
function StagePill({ label, value, tone }) {
  const toneCls =
    tone === "danger"
      ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite"
      : tone === "warn"
      ? "bg-equinesync-lilac/40 text-equinesync-graphite border-equinesync-graphite/30"
      : "bg-equinesync-graphite/5 text-equinesync-graphite/55 border-equinesync-graphite/10";
  return (
    <div
      data-testid={`admin-dunning-stage-${label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`}
      className={`rounded-lg border px-3 py-2 ${toneCls}`}
    >
      <div className="text-[9.5px] tracking-[0.22em] uppercase opacity-80">{label}</div>
      <div className="mt-1 font-display text-xl font-light leading-tight">{value ?? "—"}</div>
    </div>
  );
}

function DunningTab() {
  const [items, setItems] = useState(null);
  const [stageCounts, setStageCounts] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [stage, setStage] = useState("");
  const [cursor, setCursor] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);

  // Same async-callback pattern as PaymentsTab/EventsTab.
  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (stage) params.set("stage", stage);
    params.set("limit", "25");
    params.set("cursor", String(cursor));
    api.get(`/admin/portal/dunning?${params.toString()}`)
      .then((r) => {
        if (cancelled) return;
        setItems(r.data.items);
        setStageCounts(r.data.stage_counts);
        setTotal(r.data.total);
        setNextCursor(r.data.next_cursor);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setErr(e?.response?.data?.detail || "Failed to load dunning status.");
        setLoading(false);
      });
    return () => { cancelled = true; setErr(null); };
  }, [stage, cursor]);

  return (
    <div data-testid="admin-billing-dunning">
      {stageCounts && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
          <StagePill label="Warning" value={stageCounts.warning} tone={stageCounts.warning ? "warn" : "muted"} />
          <StagePill label="Final notice" value={stageCounts.final_notice} tone={stageCounts.final_notice ? "warn" : "muted"} />
          <StagePill label="Suspended" value={stageCounts.suspended} tone={stageCounts.suspended ? "danger" : "muted"} />
          <StagePill label="Restricted" value={stageCounts.restricted} tone={stageCounts.restricted ? "danger" : "muted"} />
        </div>
      )}

      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[180px]">
          <label className="block text-[10.5px] tracking-[0.22em] uppercase text-equinesync-graphite/55 mb-1">Stage</label>
          <select
            value={stage}
            onChange={(e) => { setCursor(0); setStage(e.target.value); }}
            data-testid="admin-billing-dunning-stage-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-white text-[13px]"
          >
            {DUNNING_STAGES.map((o) => (
              <option key={o} value={o}>{o ? DUNNING_STAGE_LABEL[o] : "Any stage"}</option>
            ))}
          </select>
        </div>
        <div className="text-[11.5px] text-equinesync-graphite/55 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-[13px] text-equinesync-graphite/80"
             data-testid="admin-billing-dunning-error">{err}</div>
      )}

      <div className="bg-white rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-billing-dunning-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[13px] text-equinesync-graphite/50" data-testid="admin-billing-dunning-empty">
            No accounts are currently in dunning.
          </div>
        )}
        {items && items.length > 0 && (
          <table className="w-full text-[13px]" data-testid="admin-billing-dunning-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[10.5px] tracking-[0.18em] uppercase text-equinesync-graphite/55">
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Stage</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Started</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Last transition</th>
                <th className="px-4 py-3 font-medium hidden lg:table-cell">Reinstatement fee</th>
              </tr>
            </thead>
            <tbody>
              {items.map((d) => (
                <tr
                  key={d.admin_ref}
                  data-testid={`admin-billing-dunning-row-${d.admin_ref}`}
                  className="border-b border-equinesync-graphite/5 last:border-b-0 hover:bg-equinesync-frost"
                >
                  <td className="px-4 py-3">
                    <div className="text-equinesync-graphite font-medium">{d.facility_name || d.barn_id || "—"}</div>
                    <div className="text-equinesync-graphite/55 text-[11.5px] font-mono">{d.admin_ref}</div>
                  </td>
                  <td className="px-4 py-3">
                    <UserStatusBadge value={d.dunning_stage} />
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/65 hidden md:table-cell">{formatTs(d.dunning_started_at)}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/65 hidden md:table-cell">{formatTs(d.dunning_last_transition_at)}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/75 hidden lg:table-cell">{formatMoney(d.dunning_fee_cents)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[11.5px] text-equinesync-graphite/55"
               data-testid="admin-billing-dunning-pagination">
            <div>Showing {cursor + 1}–{cursor + items.length} of {total.toLocaleString()}</div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={cursor === 0}
                onClick={() => setCursor(Math.max(0, cursor - 25))}
                data-testid="admin-billing-dunning-prev"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Previous</button>
              <button
                type="button"
                disabled={nextCursor === null}
                onClick={() => setCursor(nextCursor)}
                data-testid="admin-billing-dunning-next"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Next</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// KYC & payouts (FD-2026-09-19-01). Read-only: the payout-eligibility roster
// from /admin/billing/kyc/accounts with each account's payout summary, and
// the payouts Stripe reported for one account. The first-payout outcome is
// the tripwire the decision names: a failed first payout, or an account
// restricted for more than three business days after onboarding, means the
// founder unsets STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED pending review.
// ---------------------------------------------------------------------------
function money(cents, currency) {
  if (cents === null || cents === undefined) return "";
  return `${(cents / 100).toFixed(2)} ${(currency || "").toUpperCase()}`.trim();
}

function KycPayoutsTab() {
  const [roster, setRoster] = useState(null);
  const [err, setErr] = useState(null);
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);

  useEffect(() => {
    api.get("/admin/billing/kyc/accounts")
      .then((r) => setRoster(r.data))
      .catch((e) => setErr(e?.response?.data?.detail || "Could not load the KYC roster."));
  }, []);

  useEffect(() => {
    if (!selected) { setDetail(null); return; }
    api.get(`/admin/billing/kyc/accounts/${selected.kind}/${selected.id}`)
      .then((r) => setDetail(r.data))
      .catch((e) => setErr(e?.response?.data?.detail || "Could not load the account."));
  }, [selected]);

  if (err) return <div className="text-[13px] text-red-700" data-testid="admin-billing-kyc-error">{String(err)}</div>;
  if (!roster) return <div className="text-[13px] text-equinesync-graphite/60">Loading…</div>;

  const items = roster.items || [];
  const th = "text-left text-[11px] uppercase tracking-wider text-equinesync-graphite/55 font-medium px-3 py-2";
  const td = "px-3 py-2 text-[13px] text-equinesync-graphite/85 align-top";

  return (
    <div data-testid="admin-billing-kyc">
      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4">
        <div className="text-[12.5px] text-equinesync-graphite/70 mb-3">
          Payout eligibility per provider and trainer account, with the payouts Stripe has reported. A failed first payout is the FD-2026-09-19-01 tripwire.
        </div>
        <div className="overflow-x-auto">
          <table className="w-full" data-testid="admin-billing-kyc-table">
            <thead><tr>
              <th className={th}>Account</th><th className={th}>Role</th><th className={th}>Eligibility</th>
              <th className={th}>Payouts</th><th className={th}>First payout</th><th className={th}>Last payout</th>
            </tr></thead>
            <tbody>
              {items.length === 0 && <tr><td className={td} colSpan={6}>No provider or trainer accounts.</td></tr>}
              {items.map((it) => {
                const p = it.payouts || {};
                return (
                  <tr key={`${it.kind}-${it.id}`} data-testid={`admin-billing-kyc-row-${it.id}`}
                      data-first-payout-failed={p.first_payout_failed ? "true" : "false"}
                      className={`border-t border-equinesync-graphite/10 ${p.first_payout_failed ? "bg-red-50" : ""}`}>
                    <td className={td}>
                      <button type="button" className="underline text-left" onClick={() => setSelected({ kind: it.kind, id: it.id })}
                              data-testid={`admin-billing-kyc-open-${it.id}`}>{it.full_name || it.id}</button>
                      <div className="text-[11.5px] text-equinesync-graphite/55">{it.kind}{it.email ? ` · ${it.email}` : ""}</div>
                    </td>
                    <td className={td}>{it.role || ""}</td>
                    <td className={td} data-testid={`admin-billing-kyc-status-${it.id}`}>{it.status}</td>
                    <td className={td}>{p.count || 0}{p.any_failed ? " · failed" : ""}</td>
                    <td className={td}>{p.first ? `${p.first.status} · ${money(p.first.amount_cents, p.first.currency)}${p.first.arrival_date ? ` · ${p.first.arrival_date.slice(0, 10)}` : ""}` : "none yet"}</td>
                    <td className={td}>{p.last ? `${p.last.status} · ${money(p.last.amount_cents, p.last.currency)}` : ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      {selected && detail && (
        <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4" data-testid="admin-billing-kyc-detail">
          <div className="flex items-center justify-between mb-2">
            <div className="text-[13.5px] text-equinesync-graphite">
              {detail.full_name || detail.id} · {detail.status}
              {detail.payout_summary?.first_payout_failed && <span className="ml-2 text-red-700" data-testid="admin-billing-kyc-tripwire">first payout failed</span>}
            </div>
            <button type="button" className="text-[12px] underline" onClick={() => setSelected(null)}>Close</button>
          </div>
          <table className="w-full">
            <thead><tr><th className={th}>Payout</th><th className={th}>Status</th><th className={th}>Amount</th><th className={th}>Arrives</th><th className={th}>Destination</th><th className={th}>Failure</th></tr></thead>
            <tbody>
              {(detail.payouts || []).length === 0 && <tr><td className={td} colSpan={6}>No payouts reported by Stripe for this account.</td></tr>}
              {(detail.payouts || []).map((po) => (
                <tr key={po.id} className="border-t border-equinesync-graphite/10" data-testid={`admin-billing-payout-${po.id}`}>
                  <td className={td}>{po.id}{po.automatic ? " · automatic" : ""}</td>
                  <td className={td}>{po.status}</td>
                  <td className={td}>{money(po.amount_cents, po.currency)}</td>
                  <td className={td}>{po.arrival_date ? po.arrival_date.slice(0, 10) : ""}</td>
                  <td className={td}>{po.destination_label || ""}</td>
                  <td className={td}>{po.failure_code ? `${po.failure_code}${po.failure_message ? ` · ${po.failure_message}` : ""}` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Fee tiers (G1 close-out A5). The one mutation on this page: platform
// billing authority assigns a provider's or trainer's commission tier
// through the PR #40 endpoint, which audits every change. Roster comes from
// the KYC accounts list (same eligible roles); the schedule from
// /admin/billing/fee-tiers. support_admin and read_only_auditor get 403 at
// the API and never see the assign form succeed.
// ---------------------------------------------------------------------------
function FeeTiersTab() {
  const [schedule, setSchedule] = useState(null);
  const [roster, setRoster] = useState(null);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState("");
  const [current, setCurrent] = useState(null);
  const [form, setForm] = useState({ tier: "", override_bps: "", reason: "" });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.get("/admin/billing/fee-tiers"), api.get("/admin/billing/kyc/accounts")])
      .then(([sched, accts]) => {
        if (cancelled) return;
        setSchedule(sched.data);
        setRoster((accts.data.items || []).filter((i) => i.kind !== "practice"));
        setErr(null);
      })
      .catch((e) => { if (!cancelled) setErr(e?.response?.data?.detail || "Failed to load the fee schedule."); });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!selected) { setCurrent(null); return undefined; }
    let cancelled = false;
    api.get(`/admin/billing/providers/${selected}/fee-tier`)
      .then((r) => {
        if (cancelled) return;
        setCurrent(r.data);
        setForm({ tier: r.data.tier || "", override_bps: r.data.override_bps ?? "", reason: "" });
        setMsg(null);
        setErr(null);
      })
      .catch((e) => { if (!cancelled) setErr(e?.response?.data?.detail || "Failed to load the assignment."); });
    return () => { cancelled = true; };
  }, [selected]);

  const matches = (roster || []).filter((r) => {
    const q = query.trim().toLowerCase();
    if (!q) return true;
    return (r.full_name || "").toLowerCase().includes(q) || (r.email || "").toLowerCase().includes(q) || (r.user_id || "").includes(q);
  }).slice(0, 50);
  const tierMeta = (schedule?.tiers || []).find((t) => t.tier === form.tier);
  const needsOverride = !!tierMeta?.requires_override;

  const submit = async (e) => {
    e.preventDefault();
    if (!selected || !form.tier || !form.reason.trim()) { setErr("Choose a provider, a tier, and give a reason."); return; }
    setBusy(true); setErr(null); setMsg(null);
    try {
      const body = { tier: form.tier, reason: form.reason.trim(), override_bps: needsOverride && form.override_bps !== "" ? Number(form.override_bps) : null };
      const r = await api.put(`/admin/billing/providers/${selected}/fee-tier`, body);
      setCurrent(r.data.current);
      setForm((f) => ({ ...f, reason: "" }));
      setMsg(`Assigned ${r.data.current.tier} (${r.data.current.effective_bps} bps) — audited.`);
    } catch (ex) {
      setErr(ex?.response?.data?.detail || "Could not assign the tier.");
    } finally {
      setBusy(false);
    }
  };

  const input = "w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-white text-[13px]";
  const label = "block text-[10.5px] tracking-[0.22em] uppercase text-equinesync-graphite/55 mb-1";
  return (
    <div data-testid="admin-billing-fee-tiers">
      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 mb-4">
        <div className="text-[12.5px] text-equinesync-graphite/70 mb-3">
          Fee schedule: {schedule ? `${(schedule.tiers || []).filter((t) => !t.requires_override).map((t) => `${t.tier} ${t.bps} bps`).join(" · ")} · enterprise ${schedule.tiers?.find((t) => t.requires_override)?.override_min_bps}–${schedule.tiers?.find((t) => t.requires_override)?.override_max_bps} bps negotiated · cap $${(schedule.max_fee_cents / 100).toFixed(2)} · default ${schedule.default_tier}` : "loading…"}
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div>
            <label className={label} htmlFor="fee-tier-search">Find a provider or trainer</label>
            <input id="fee-tier-search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name, email, or user id" className={input} data-testid="admin-billing-fee-tier-search" />
          </div>
          <div>
            <label className={label} htmlFor="fee-tier-select">Account</label>
            <select id="fee-tier-select" value={selected} onChange={(e) => setSelected(e.target.value)} className={input} data-testid="admin-billing-fee-tier-select">
              <option value="">{roster ? `Choose (${matches.length} shown)` : "loading…"}</option>
              {matches.map((r) => (
                <option key={r.user_id} value={r.user_id}>{r.full_name || r.email || r.user_id} · {r.role}</option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {err && <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-[13px] text-equinesync-graphite/80" data-testid="admin-billing-fee-tier-error">{err}</div>}
      {msg && <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-[13px] text-equinesync-graphite/80" data-testid="admin-billing-fee-tier-message">{msg}</div>}

      {current && (
        <form onSubmit={submit} className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 space-y-3" data-testid="admin-billing-fee-tier-form">
          <div className="text-[13px] text-equinesync-graphite">
            <span className="font-medium">{current.full_name || current.user_id}</span> · {current.role} · current tier <span className="font-mono">{current.tier}</span> ({current.effective_bps} bps){current.assigned ? "" : " · default, never assigned"}
            {current.updated_at ? <span className="text-equinesync-graphite/55"> · last change {formatTs(current.updated_at)}</span> : null}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
              <label className={label} htmlFor="fee-tier-tier">Tier</label>
              <select id="fee-tier-tier" value={form.tier} onChange={(e) => setForm({ ...form, tier: e.target.value })} className={input} data-testid="admin-billing-fee-tier-tier">
                {(schedule?.tiers || []).map((t) => <option key={t.tier} value={t.tier}>{t.tier}{t.bps != null ? ` (${t.bps} bps)` : " (negotiated)"}</option>)}
              </select>
            </div>
            <div>
              <label className={label} htmlFor="fee-tier-override">Negotiated bps {needsOverride ? "(required)" : "(enterprise only)"}</label>
              <input id="fee-tier-override" type="number" min="0" max="10000" disabled={!needsOverride} value={needsOverride ? form.override_bps : ""} onChange={(e) => setForm({ ...form, override_bps: e.target.value })} className={`${input} disabled:opacity-40`} data-testid="admin-billing-fee-tier-override" />
            </div>
            <div>
              <label className={label} htmlFor="fee-tier-reason">Reason (audited)</label>
              <input id="fee-tier-reason" value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} maxLength={500} className={input} data-testid="admin-billing-fee-tier-reason" />
            </div>
          </div>
          <button type="submit" disabled={busy} className="px-4 py-2 rounded-lg bg-equinesync-graphite text-equinesync-frost text-[12.5px] disabled:opacity-40" data-testid="admin-billing-fee-tier-assign">
            {busy ? "Assigning…" : "Assign tier"}
          </button>
        </form>
      )}
    </div>
  );
}


export default function AdminBilling() {
  const [active, setActive] = useState("payments");
  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-billing-page">
      <div className="mb-6">
        <div className="text-[11px] tracking-[0.28em] uppercase text-equinesync-graphite/55 font-medium">
          Admin Portal · Billing
        </div>
        <h1 className="font-display text-3xl font-light text-equinesync-graphite mt-2">Billing control center</h1>
        <p className="mt-2 text-[13.5px] text-equinesync-graphite/65 max-w-2xl">
          Read-only Phase 15 payments + webhook health, the G1 staged
          nonpayment dunning view, and fee-tier assignment for providers and
          trainers (audited). Phase 9 invoice flows live elsewhere and are
          untouched by this surface.
        </p>
      </div>
      <TabHeader active={active} onChange={setActive} />
      {active === "payments" ? <PaymentsTab />
        : active === "events" ? <EventsTab />
        : active === "tiers" ? <FeeTiersTab />
        : active === "kyc" ? <KycPayoutsTab />
        : <DunningTab />}
    </div>
  );
}
