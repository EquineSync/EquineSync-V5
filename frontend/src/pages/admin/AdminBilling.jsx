/**
 * AdminBilling — Billing Control Center (Admin-5).
 *
 * One page, two tabs:
 *   1. Payments        — Phase 15 subscription_invoices (read-only)
 *   2. Webhook events  — billing_events table with retry states
 *   3. Dunning         — the G1 staged nonpayment roster (read-only)
 *   Free periods       — an administrator's comped plans with an end (FreePeriodsTab), switched by
 *                        FINANCE_FEATURES=free_period; its writes are a super admin's
 * Historical fee-tier authoring was retired by FD-2026-09-28-39.
 *
 * Strict guardrails:
 *   - Read-only, except on KYC & payouts: "Read again from Stripe", the hold on new
 *     payments (KycPayoutHold) and recording a review (KycReviews), each shown only
 *     when the server says the reader may use it. Legacy fee-tier assignments remain historical records.
 *   - support_admin gets 403 on both tabs (enforced at the API layer);
 *     this page also defensively hides itself for them via
 *     canSeeAdminSection("billing").
 *   - Approved palette only (Graphite / Slate / Frost / Lilac).
 *   - NO Phase 9 invoices. NO Stripe IDs.
 */
import React, { useCallback, useEffect, useState } from "react";
import { Receipt, Activity, AlertTriangle, Landmark, CalendarClock } from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminErrorText, adminReadError } from "../../lib/adminErrorText";
import UserStatusBadge from "./UserStatusBadge";
import AdminTableScroll from "./AdminTableScroll";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import KycPayoutHold, { newKey } from "./KycPayoutHold";
import KycReviews from "./KycReviews";
import FreePeriodsTab from "./FreePeriodsTab";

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
  { key: "events", label: "Webhook Events", Icon: Activity },
  { key: "dunning", label: "Dunning", Icon: AlertTriangle },
  { key: "kyc", label: "KYC & Payouts", Icon: Landmark },
  { key: "free-periods", label: "Free Periods", Icon: CalendarClock },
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
    <div className="flex flex-wrap items-center gap-1 mb-4" data-testid="admin-billing-tabs" role="tablist">
      {TABS.map(({ key, label, Icon }) => (
        <button
          key={key}
          type="button"
          role="tab"
          aria-selected={active === key}
          onClick={() => onChange(key)}
          data-testid={`admin-billing-tab-${key}`}
          className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[14px] tracking-wide transition-colors ${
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
        setErr(adminReadError(e, "Failed to load payments."));
        setLoading(false);
      });
    return () => { cancelled = true; setErr(null); };
  }, [status, cursor]);

  return (
    <div data-testid="admin-billing-payments">
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[180px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Status</label>
          <select
            value={status}
            onChange={(e) => { setCursor(0); setStatus(e.target.value); }}
            data-testid="admin-billing-payments-status-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
          >
            {PAY_STATUSES.map((o) => (<option key={o} value={o}>{o || "Any status"}</option>))}
          </select>
        </div>
        <div className="text-[14px] text-equinesync-graphite/70 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-billing-payments-error">{err}</div>
      )}

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-billing-payments-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-billing-payments-empty">
            No payments match the current filters.
          </div>
        )}
        {items && items.length > 0 && (
          <AdminTableScroll label="Payments table">
          <table className="w-full text-[14px]" data-testid="admin-billing-payments-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Amount</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Period</th>
                <th className="px-4 py-3 font-medium">Due</th>
                <th className="px-4 py-3 font-medium">Failures</th>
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
                    <div className="text-equinesync-graphite/70 text-[14px] font-mono">{p.admin_ref}</div>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{formatMoney(p.amount_cents)}</td>
                  <td className="px-4 py-3">
                    {p.status ? <UserStatusBadge value={p.status} /> : <span className="text-equinesync-graphite/70">—</span>}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/70">
                    <span className="whitespace-nowrap">{p.period_start ? formatTs(p.period_start) : "—"} →</span>{" "}
                    <span className="whitespace-nowrap">{p.period_end ? formatTs(p.period_end) : "—"}</span>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/70 whitespace-nowrap">{formatTs(p.due_date)}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{p.payment_failure_count ?? 0}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </AdminTableScroll>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[14px] text-equinesync-graphite/70"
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
        setErr(adminReadError(e, "Failed to load webhook events."));
        setLoading(false);
      });
    return () => { cancelled = true; setErr(null); };
  }, [processingStatus, cursor]);

  return (
    <div data-testid="admin-billing-events">
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[220px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Processing status</label>
          <select
            value={processingStatus}
            onChange={(e) => { setCursor(0); setProcessingStatus(e.target.value); }}
            data-testid="admin-billing-events-status-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
          >
            {EVENT_STATUSES.map((o) => (<option key={o} value={o}>{o || "Any status"}</option>))}
          </select>
        </div>
        <div className="text-[14px] text-equinesync-graphite/70 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-billing-events-error">{err}</div>
      )}

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-billing-events-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-billing-events-empty">
            No webhook events match the current filters.
          </div>
        )}
        {items && items.length > 0 && (
          <AdminTableScroll label="Webhook events table">
          <table className="w-full text-[14px]" data-testid="admin-billing-events-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">
                <th className="px-4 py-3 font-medium">Event type</th>
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Retries</th>
                <th className="px-4 py-3 font-medium">Created</th>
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
                    <div className="text-equinesync-graphite/70 text-[14px] font-mono">{ev.admin_ref}</div>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{ev.facility_name || ev.barn_id || "—"}</td>
                  <td className="px-4 py-3">
                    {ev.processing_status ? <UserStatusBadge value={ev.processing_status} /> : <span className="text-equinesync-graphite/70">—</span>}
                    {ev.operator_note ? (
                      <div className="text-equinesync-graphite/70 text-[14px] mt-1" data-testid={`admin-billing-event-note-${ev.admin_ref}`}>
                        Note: {ev.operator_note}
                      </div>
                    ) : null}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{ev.retry_count ?? 0}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/70 whitespace-nowrap">{formatTs(ev.event_created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </AdminTableScroll>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[14px] text-equinesync-graphite/70"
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
      : "bg-equinesync-graphite/5 text-equinesync-graphite/70 border-equinesync-graphite/10";
  return (
    <div
      data-testid={`admin-dunning-stage-${label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`}
      className={`rounded-lg border px-3 py-2 ${toneCls}`}
    >
      <div className="text-[14px] tracking-[0.22em] uppercase">{label}</div>
      <div className="mt-1 font-display text-xl font-medium leading-tight">{value ?? "—"}</div>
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
        setErr(adminReadError(e, "Failed to load dunning status."));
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

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[180px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Stage</label>
          <select
            value={stage}
            onChange={(e) => { setCursor(0); setStage(e.target.value); }}
            data-testid="admin-billing-dunning-stage-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
          >
            {DUNNING_STAGES.map((o) => (
              <option key={o} value={o}>{o ? DUNNING_STAGE_LABEL[o] : "Any stage"}</option>
            ))}
          </select>
        </div>
        <div className="text-[14px] text-equinesync-graphite/70 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-billing-dunning-error">{err}</div>
      )}

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-billing-dunning-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-billing-dunning-empty">
            No accounts are currently in dunning.
          </div>
        )}
        {items && items.length > 0 && (
          <AdminTableScroll label="Dunning table">
          <table className="w-full text-[14px]" data-testid="admin-billing-dunning-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Stage</th>
                <th className="px-4 py-3 font-medium">Started</th>
                <th className="px-4 py-3 font-medium">Last transition</th>
                <th className="px-4 py-3 font-medium">Reinstatement fee</th>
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
                    <div className="text-equinesync-graphite/70 text-[14px] font-mono">{d.admin_ref}</div>
                  </td>
                  <td className="px-4 py-3">
                    <UserStatusBadge value={d.dunning_stage} />
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/70 whitespace-nowrap">{formatTs(d.dunning_started_at)}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/70 whitespace-nowrap">{formatTs(d.dunning_last_transition_at)}</td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{formatMoney(d.dunning_fee_cents)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </AdminTableScroll>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[14px] text-equinesync-graphite/70"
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
// KYC & payouts (FD-2026-09-19-01): the payout-eligibility roster
// from /admin/billing/kyc/accounts with each account's payout summary, and
// the payouts Stripe reported for one account. The first-payout outcome is
// the tripwire the decision names: a failed first payout, or an account
// restricted for more than three business days after onboarding, means the
// founder unsets STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED pending review.
// ---------------------------------------------------------------------------
const keyOf = (account) => (account ? `${account.kind}/${account.id}` : null);

function money(cents, currency) {
  if (cents === null || cents === undefined) return "";
  return `${(cents / 100).toFixed(2)} ${(currency || "").toUpperCase()}`.trim();
}

// FF-33-R004: an operator re-reads one Connected Account from Stripe when its
// webhook was lost or rejected. Shown only when the detail's resync_enabled says
// so: FINANCE_FEATURES=connect_resync is on and the reader may run the resync
// (with IDENTITY_FEATURES=platform_role_matrix on, the founder alone; FF-42-R001
// H3). Reads Stripe, never writes to it.
// What it keeps ({reason, busy, notice, result, key, keyFor, unknown}) is the page's: the form goes while the account is re-read, and a
// refusal that arrives then must still be shown.
// The server runs one resync once per Idempotency-Key (backend/core/admin_action_claims.py). A key is made when a reason is
// sent, and sent again with the same reason until the server answers for it: with a result, or with a 409, which is the
// answer about that key (all but "still running"). A lost answer leaves the try unknown: it keeps its key and its reason,
// also when the account is left, and a later refusal before the resync (the authenticator step, a sign-in, a rate limit)
// says nothing about it. The server's own words are shown, including the ones that say the resync was done and only its
// closing record was lost, except where they tell the caller what to do with a key: the person only has the button.
const RAN_NOTHING = new Set(["audit_unavailable", "audit_context_invalid"]);
const PRESS_AGAIN = "Nothing was changed. To read the account from Stripe, press Read again.";
const BUTTON_WORDS = {
  admin_action_in_progress: "This account may still be being read again. Press Read again in a moment: it won't run twice.",
  admin_action_unresolved: "This account may already have been read again, and the result couldn't be confirmed. Check its status. "
    + "To read it again, press Read again.",
  admin_action_store_unavailable: "The record of this action couldn't be read or saved, so this try changed nothing. Wait a minute, then press Read again.",
  admin_action_not_applied: PRESS_AGAIN,
  admin_action_mismatch: PRESS_AGAIN,
  admin_action_key_required: PRESS_AGAIN,
  admin_action_key_invalid: PRESS_AGAIN,
};
// admin_action_uncertain has two meanings. With this outcome the resync stopped partway; otherwise it was done.
const STOPPED_PARTWAY = { admin_action_uncertain: "This account may have been read again, and the result couldn't be confirmed. "
  + "Check its status, then press Read again to confirm it: it won't run twice." };
// Beside a try that is not confirmed, once the account was read and the form is no longer offered.
const NO_BUTTON = "You can't read accounts again from here now, so ask someone who can to check this one.";
const MAY_HAVE_CHANGED = new Set(["admin_action_uncertain", "admin_action_unresolved"]);
const EARLIER = "Your earlier try is not confirmed yet: press Read again, and it won't run twice.";

function readAgainRefusal(error, wasUnknown) {
  const status = error?.response?.status;
  const detail = error?.response?.data?.detail;
  const code = detail?.code;
  const reread = MAY_HAVE_CHANGED.has(code);
  const saidOr = (fallback) => adminErrorText(error, fallback,
    detail?.audit_outcome === "uncertain" ? { ...BUTTON_WORDS, ...STOPPED_PARTWAY } : BUTTON_WORDS);
  if (status === 409 && code !== "admin_action_in_progress") {
    return { over: true, unknown: false, reread, said: saidOr("Nothing was changed.") };
  }
  // The runner took this key again and stopped before the write (the 502 is the route's own: Stripe could not be read).
  // It never does that for a key whose write began, so no earlier try under it changed anything either.
  if (RAN_NOTHING.has(code) || (status === 502 && typeof detail === "string")) {
    return { unknown: false, said: saidOr("Nothing was changed.") };
  }
  const refused = Boolean(error?.notSent) || code === "admin_action_store_unavailable"
    || (status >= 400 && status < 500 && status !== 408 && status !== 409);
  if (!refused) {
    return { unknown: true, reread, said: saidOr("The answer didn't arrive, so it isn't known yet whether the account "
      + "was read again. Press Read again: it won't run twice.") };
  }
  const said = privilegedSessionCode(error) === "step_up_required"
    ? `Enter your authenticator code in the box that opened, then press Read again.${wasUnknown ? "" : " Nothing was read yet."}`
    : error?.notSent ? error.message : saidOr("The request was refused before Stripe was read.");
  return { unknown: wasUnknown, said: wasUnknown ? `${said} ${EARLIER}` : said };
}

function KycResync({ account, kept, onKept, onDone, onReread }) {
  const { reason = "", busy = false, notice = null, key = null, keyFor = null, unknown = false } = kept;

  const submit = async (event) => {
    event.preventDefault();
    const why = reason.trim();
    if (busy || why.length < 3) return;
    const again = Boolean(key) && keyFor === why;
    const sent = again ? key : newKey("kyc-resync");
    const wasUnknown = again && unknown;
    onKept(account, { busy: true, notice: null, result: null, key: sent, keyFor: why });
    try {
      const r = await api.post(`/admin/billing/kyc/accounts/${account.kind}/${account.id}/resync`, { reason: why },
        { headers: { "Idempotency-Key": sent } });
      const said = r.data.changed
        ? `When Stripe was read, this account went from ${r.data.previous_status} to ${r.data.status}.`
        : `When Stripe was read, this account's status stayed ${r.data.status}.`;
      onDone(account, r.data.notice ? `${said} ${r.data.notice}` : said);
    } catch (error) {
      const { over, unknown: still, reread, said } = readAgainRefusal(error, wasUnknown);
      onKept(account, { busy: false, notice: said, unknown: still, ...(still ? { reason: why } : {}),
        ...(over ? { key: null, keyFor: null } : {}) });
      if (reread) onReread(account);
    }
  };

  return (
    <form onSubmit={submit} className="mb-3 border-t border-equinesync-graphite/10 pt-3" data-testid="admin-billing-kyc-resync">
      <label className="block text-[14px] text-equinesync-graphite/85 mb-1" htmlFor="kyc-resync-reason">
        Read this account again from Stripe
      </label>
      <div className="text-[14px] text-equine-inkMuted mb-2">
        For an account whose Stripe update never arrived. It rewrites payout eligibility from what Stripe says now.
      </div>
      <div className="flex gap-2">
        <input id="kyc-resync-reason" value={reason} readOnly={unknown} onChange={(e) => onKept(account, { reason: e.target.value })} maxLength={2000}
               placeholder="Why (kept in the billing log)" data-testid="admin-billing-kyc-resync-reason"
               className="flex-1 border border-equinesync-graphite/20 rounded-md px-2 py-1 text-[14px]" />
        <button type="submit" disabled={busy || reason.trim().length < 3} data-testid="admin-billing-kyc-resync-submit"
                className="px-3 py-1 rounded-md border border-equinesync-graphite/30 text-[14px] disabled:opacity-50">
          {busy ? "Reading…" : "Read again"}
        </button>
      </div>
      {notice && <div className="mt-2 text-[14px] text-equinesync-graphite/85" role="status" data-testid="admin-billing-kyc-resync-notice">{notice}</div>}
    </form>
  );
}

// `changes` counts, per account, the answers after which it has to be read again. The page keeps it with the holds, so
// an answer to something sent before the tab was left and reopened still reaches the tab that is open now.
function KycPayoutsTab({ selected, onSelect, holds, onHold, onHoldAnswer, reviews, onReview, onReviewAnswer, resyncs, onResync, changes, onChanged }) {
  const [roster, setRoster] = useState(null);
  const [err, setErr] = useState(null);
  // The open account's last read, or its failure, each with the count of changes it was read at. One account's failed
  // read is its own: it is shown in the account's place and the roster stays.
  const [read, setRead] = useState(null);
  const resync = resyncs[keyOf(selected)] || {};
  const [reloads, setReloads] = useState(0);
  const [detailReloads, setDetailReloads] = useState(0);

  useEffect(() => {
    let current = true;  // a roster answer older than the latest read is dropped
    api.get("/admin/billing/kyc/accounts")
      .then((r) => { if (current) { setRoster(r.data); setErr(null); } })
      .catch((e) => { if (current) setErr(adminReadError(e, "Could not load the KYC roster.")); });
    return () => { current = false; };
  }, [reloads, changes]);

  const at = (selected && changes[keyOf(selected)]) || 0;
  useEffect(() => {
    if (!selected) return undefined;
    let current = true;  // so is an account's
    api.get(`/admin/billing/kyc/accounts/${selected.kind}/${selected.id}`)
      .then((r) => { if (current) setRead({ at, detail: r.data }); })
      .catch((e) => { if (current) setRead({ at, error: adminReadError(e, "Could not load the account.") }); });
    return () => { current = false; };
  }, [selected, detailReloads, at]);
  // A copy read before the latest change is not shown, not even until the next read answers.
  const shown = read && read.at === at ? read : null;
  const detail = shown?.detail || null;
  const detailErr = shown?.error || null;

  // never show one account, or its failure, while the next one loads
  const open = (account) => { setRead(null); onSelect(account); };
  const readRosterAgain = () => { setErr(null); setReloads((n) => n + 1); };
  const readAccountAgain = () => { setRead(null); setDetailReloads((n) => n + 1); };
  const resynced = (account, result) => {
    onResync(account, { reason: "", busy: false, result, key: null, keyFor: null, unknown: false });
    onChanged(account);
  };
  // a result already showing when a hold or lift is sent is about the account before it
  const holdChanged = (account, patch) => { if (patch.busy) onResync(account, { result: null }); onHold(account, patch); };

  const rosterFailed = err && (
    <div className="text-[14px] mb-3">
      <div className="font-medium text-equinesync-graphite" role="alert" data-testid="admin-billing-kyc-error">{String(err)}</div>
      <button type="button" onClick={readRosterAgain} data-testid="admin-billing-kyc-retry"
              className="mt-2 px-3 py-1 rounded-md border border-equinesync-graphite/30 text-[14px]">
        Try again
      </button>
    </div>
  );
  // with no roster yet the failure is the whole tab; a failed reload keeps the roster read before
  if (err && !roster) {
    return rosterFailed;
  }
  if (!roster) return <div className="text-[14px] text-equinesync-graphite/70">Loading…</div>;

  const items = roster.items || [];
  const openItem = selected ? items.find((it) => it.kind === selected.kind && it.id === selected.id) : null;
  const openName = (openItem && openItem.full_name) || (selected && selected.id) || "";
  const th = "text-left text-[14px] uppercase tracking-wider text-equinesync-graphite/70 font-medium px-3 py-2";
  const td = "px-3 py-2 text-[14px] text-equinesync-graphite/85 align-top";

  return (
    <div data-testid="admin-billing-kyc">
      {rosterFailed}
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4">
        <div className="text-[14px] text-equinesync-graphite/70 mb-3">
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
                      className={`border-t border-equinesync-graphite/10 ${p.first_payout_failed ? "bg-equinesync-lilac/20" : ""}`}>
                    <td className={td}>
                      <button type="button" className="underline text-left" onClick={() => open({ kind: it.kind, id: it.id })}
                              data-testid={`admin-billing-kyc-open-${it.id}`}>{it.full_name || it.id}</button>
                      <div className="text-[14px] text-equinesync-graphite/70">{it.kind}{it.email ? ` · ${it.email}` : ""}</div>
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
      {selected && resync.result && (
        <div className="mb-3 text-[14px] text-equinesync-graphite/85" role="status" data-testid="admin-billing-kyc-resync-result">{resync.result}</div>
      )}
      {selected && resync.notice && !detail?.resync_enabled && (  // the form that shows it is away while the account is read
        <div className="mb-3 text-[14px] text-equinesync-graphite/85" role="status" data-testid="admin-billing-kyc-resync-notice">
          {resync.notice}{detail && resync.unknown ? ` ${NO_BUTTON}` : ""}
        </div>
      )}
      {selected && (
        <KycPayoutHold key={keyOf(selected)} account={selected} name={openName} detail={detail}
                       failed={Boolean(detailErr)}
                       entry={holds[keyOf(selected)]} onEntry={holdChanged} onAnswer={onHoldAnswer} />
      )}
      {selected && (
        <KycReviews key={`reviews-${keyOf(selected)}`} account={selected} name={openName} detail={detail}
                    failed={Boolean(detailErr)}
                    entry={reviews[keyOf(selected)]} onEntry={onReview} onAnswer={onReviewAnswer} />
      )}
      {selected && !detail && !detailErr && (
        <div className="text-[14px] text-equinesync-graphite/70" data-testid="admin-billing-kyc-detail-loading">Loading {openName}…</div>
      )}
      {selected && detailErr && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4" data-testid="admin-billing-kyc-detail-failed">
          <div className="text-[14px] text-equinesync-graphite mb-1">{openName}</div>
          <div className="text-[14px] font-medium text-equinesync-graphite" role="alert" data-testid="admin-billing-kyc-detail-error">{String(detailErr)}</div>
          <div className="mt-2 flex gap-3">
            <button type="button" onClick={readAccountAgain} data-testid="admin-billing-kyc-detail-retry"
                    className="px-3 py-1 rounded-md border border-equinesync-graphite/30 text-[14px]">
              Try again
            </button>
            <button type="button" className="text-[14px] underline" onClick={() => open(null)}
                    data-testid="admin-billing-kyc-detail-failed-close">Close</button>
          </div>
        </div>
      )}
      {selected && detail && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4" data-testid="admin-billing-kyc-detail">
          <div className="flex items-center justify-between mb-2">
            <div className="text-[14px] text-equinesync-graphite">
              {detail.full_name || detail.id} · {detail.status}
              {detail.payout_summary?.first_payout_failed && <span className="ml-2 rounded-full bg-equinesync-lilac/40 px-2 font-medium text-equinesync-graphite" data-testid="admin-billing-kyc-tripwire">first payout failed</span>}
            </div>
            <button type="button" className="text-[14px] underline" onClick={() => open(null)}>Close</button>
          </div>
          {detail.resync_enabled && <KycResync account={selected} kept={resync} onKept={onResync} onDone={resynced} onReread={onChanged} />}
          <AdminTableScroll label="Account payouts table">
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
          </AdminTableScroll>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Historical fee assignments remain evidence; active authoring is retired.
export default function AdminBilling() {
  const [active, setActive] = useState("payments");
  // What each account's hold panel keeps (KycPayoutHold). It is the page's, so an action whose answer was lost keeps
  // its key while another account or tab is open.
  const [holds, setHolds] = useState({});
  // The same for its review form (KycReviews).
  const [reviews, setReviews] = useState({});
  // Each account's "Read again from Stripe": its form and its last result. It stays while the account is re-read or
  // when that fails. It goes when the account or the tab is left, unless it is still running or its answer was lost: that
  // one is kept for when the account is next opened, and no second one can be started over it.
  const [resyncs, setResyncs] = useState({});
  const onResync = useCallback((account, patch) => setResyncs((all) => (
    { ...all, [keyOf(account)]: { ...all[keyOf(account)], ...patch } })), []);
  const [changes, setChanges] = useState({});
  const [selected, setSelected] = useState(null);
  // The free periods' writes (FreePeriodsTab), by form, and a count of their answers, after which the list and the open
  // record are read again. Both are the page's, so an answer that comes while another tab is open is still shown.
  const [freePeriodWrites, setFreePeriodWrites] = useState({});
  const [freePeriodChanges, setFreePeriodChanges] = useState(0);
  const onFreePeriodWrite = useCallback((key, patch) => setFreePeriodWrites((all) => (
    { ...all, [key]: { ...all[key], ...patch } })), []);
  const onFreePeriodChanged = useCallback(() => setFreePeriodChanges((n) => n + 1), []);
  const onHold = useCallback((account, patch) => setHolds((all) => (
    { ...all, [keyOf(account)]: { ...all[keyOf(account)], ...patch } })), []);
  const onChanged = useCallback((account) => setChanges((all) => (
    { ...all, [keyOf(account)]: (all[keyOf(account)] || 0) + 1 })), []);
  const onHoldAnswer = useCallback((account, patch) => { onHold(account, patch); onChanged(account); }, [onHold, onChanged]);
  const onReview = useCallback((account, patch) => setReviews((all) => (
    { ...all, [keyOf(account)]: { ...all[keyOf(account)], ...patch } })), []);
  const onReviewAnswer = useCallback((account, patch) => { onReview(account, patch); onChanged(account); }, [onReview, onChanged]);
  // Leaving an account drops what was said about an action that is over; one still open keeps its words and its key.
  const select = (account) => {
    setResyncs((all) => (all[keyOf(selected)]?.busy || all[keyOf(selected)]?.unknown ? all : { ...all, [keyOf(selected)]: undefined }));
    setHolds((all) => {
      const { [keyOf(selected)]: left, ...others } = all;
      if (!left || left.busy || left.unknown) return all;
      return left.key || left.reason || left.until
        ? { ...others, [keyOf(selected)]: { ...left, said: null, standing: false, tied: false, badEnd: false } } : others;
    });
    setReviews((all) => {
      const { [keyOf(selected)]: left, ...others } = all;
      if (!left || left.busy || left.unknown) return all;
      return left.key || left.note || left.outcome
        ? { ...others, [keyOf(selected)]: { ...left, said: null, badOutcome: false, badNote: false } } : others;
    });
    setSelected(account);
  };
  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-billing-page">
      <div className="mb-6">
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
          Admin Portal · Billing
        </div>
        <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">Billing Control Center</h1>
        <p className="mt-2 text-[14px] text-equinesync-graphite/70 max-w-2xl">
          Payments, webhook health, nonpayment notices and payout readiness, with reviews of payout accounts and holds on new payments to a payee, and the free periods administrators give. Historical provider fee tiers are retired; current payment quotes use the approved fee schedule.
        </p>
      </div>
      <TabHeader active={active} onChange={(tab) => { if (tab !== active) { select(null); setActive(tab); } }} />
      {active === "payments" ? <PaymentsTab />
        : active === "events" ? <EventsTab />
        : active === "kyc" ? <KycPayoutsTab selected={selected} onSelect={select} holds={holds} onHold={onHold}
                                             onHoldAnswer={onHoldAnswer} reviews={reviews} onReview={onReview} onReviewAnswer={onReviewAnswer}
                                             resyncs={resyncs} onResync={onResync} changes={changes} onChanged={onChanged} />
        : active === "free-periods" ? <FreePeriodsTab writes={freePeriodWrites} onWrite={onFreePeriodWrite}
                                                      changes={freePeriodChanges} onChanged={onFreePeriodChanged} />
        : <DunningTab />}
    </div>
  );
}
