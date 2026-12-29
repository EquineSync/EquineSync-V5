import { useSearchParams } from "react-router-dom";
/**
 * AdminFacilities — read-only cross-facility roster (Admin-4).
 *
 * Search by name, filter by tier/status, paginated. Row click opens
 * the facility-detail drawer. ZERO mutation buttons — Admin-4 is
 * strictly read-only per the locked plan (1a).
 */
import React, { useEffect, useState } from "react";
import { api, activeBarn, fmtDate } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { PLAN_ORDER } from "../../lib/subscriptionBilling";
import UserStatusBadge from "./UserStatusBadge";
import AdminRowOpen from "./AdminRowOpen";
import AdminTableScroll from "./AdminTableScroll";
import AdminFacilityDrawer from "./AdminFacilityDrawer";

const TIER_OPTIONS = ["", ...PLAN_ORDER];
const planLabel = (tier) => (tier || "")
  .split("_")
  .filter(Boolean)
  .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
  .join(" ");

const formatTs = (iso) => fmtDate(iso); // G1 A17: shared, date-only safe

const usageLabel = (used, limit) => {
  if (limit == null) return `${used} / ∞`;
  return `${used} / ${limit}`;
};

export default function AdminFacilities() {
  const {user}=useAuth();
  const [params]=useSearchParams();
  const key=JSON.stringify([user?.id,activeBarn?.get?.()||user?.barn_id||user?.primary_barn_id,user?.role,user?.platform_role,params.get("facility")]);
  return user?.id ? <AdminFacilitiesBody key={key}/> : <p>Sign in to review facilities.</p>;
}

function AdminFacilitiesBody() {
  const {capture,requestConfig,locked}=useOperationalContext();
  const [params]=useSearchParams();
  const [items, setItems] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);

  const [q, setQ] = useState("");
  const [tier, setTier] = useState("");
  const [cursor, setCursor] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);
  const [openBarnId, setOpenBarnId] = useState(params.get("facility"));
  // Admin-4b: bump when a mutation happens in the drawer so the
  // list re-renders with the updated status / name / etc.
  const [listTick, setListTick] = useState(0);

  // All state transitions live inside async callbacks (see
  // AdminDashboard for the same pattern). Filter/page changes keep
  // the previous data visible until the new payload lands (SWR-style)
  // — that satisfies `react-hooks/set-state-in-effect` without
  // changing what users see meaningfully.
  useEffect(() => {
    if(locked)return;
    const current=capture();
    let cancelled = false;
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (tier) params.set("tier", tier);
    params.set("limit", "25");
    params.set("cursor", String(cursor));
    api.get(`/admin/portal/facilities?${params.toString()}`,requestConfig)
      .then((r) => {
        if (cancelled||!current()) return;
        setItems(r.data.items);
        setTotal(r.data.total);
        setNextCursor(r.data.next_cursor);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled||!current()) return;
        setErr(adminReadError(e, "Failed to load facilities."));
        setLoading(false);
      });
    return () => { cancelled = true; };
  }, [q, tier, cursor, listTick,capture,requestConfig,locked]);

  if(locked)return <p>Facility details are locked. Reopen in your current context.</p>;
  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-facilities-page">
      <div className="mb-6">
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
          Admin Portal · Facilities
        </div>
        <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">Facility roster</h1>
        <p className="mt-2 text-[14px] text-equinesync-graphite/70 max-w-2xl">
          Cross-facility visibility for every platform role. Open a row to edit profile
          fields or soft-disable the facility, where your platform role allows it.
          Subscription data is summary-only — drill-down lives in Admin-5.
        </p>
      </div>

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3"
           data-testid="admin-facilities-filters">
        <div className="flex-1 min-w-[220px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Search</label>
          <input
            type="text"
            value={q}
            onChange={(e) => { setCursor(0); setQ(e.target.value); }}
            placeholder="Facility name"
            data-testid="admin-facilities-search"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equinesync-frost text-[14px] focus:outline-none focus:border-equinesync-slate"
          />
        </div>
        <div className="min-w-[160px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Tier</label>
          <select
            value={tier}
            onChange={(e) => { setCursor(0); setTier(e.target.value); }}
            data-testid="admin-facilities-tier-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
          >
            {TIER_OPTIONS.map((o) => (<option key={o} value={o}>{o ? planLabel(o) : "Any tier"}</option>))}
          </select>
        </div>
        <div className="text-[14px] text-equinesync-graphite/70 ml-auto">{total.toLocaleString()} total</div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-facilities-error">{err}</div>
      )}

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-facilities-loading">
            {[0,1,2,3,4].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-facilities-empty">
            No facilities match the current filters.
          </div>
        )}
        {items && items.length > 0 && (
          <AdminTableScroll label="Facilities table">
          <table className="w-full text-[14px]" data-testid="admin-facilities-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">
                <th className="px-4 py-3 font-medium">Facility</th>
                <th className="px-4 py-3 font-medium">Tier</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Status</th>
                <th className="px-4 py-3 font-medium">Horses</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Users</th>
                <th className="px-4 py-3 font-medium hidden lg:table-cell">Created</th>
              </tr>
            </thead>
            <tbody>
              {items.map((b) => (
                <tr
                  key={b.id}
                  data-testid={`admin-facilities-row-${b.id}`}
                  onClick={() => setOpenBarnId(b.id)}
                  className="border-b border-equinesync-graphite/5 last:border-b-0 hover:bg-equinesync-frost cursor-pointer"
                >
                  <td className="px-4 py-3">
                    <AdminRowOpen record={b.id} onOpen={() => setOpenBarnId(b.id)}>
                      <span className="block text-equinesync-graphite font-medium">{b.name || "—"}</span>{" "}
                      <span className="block text-equinesync-graphite/70 text-[14px]">{b.id}</span>
                    </AdminRowOpen>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{b.subscription_tier_code || "—"}</td>
                  <td className="px-4 py-3 hidden md:table-cell">
                    {b.subscription_status ? <UserStatusBadge value={b.subscription_status} /> : <span className="text-equinesync-graphite/70">—</span>}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">
                    {usageLabel(b.usage?.horses_used, b.usage?.horses_limit)}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75 hidden md:table-cell">
                    {usageLabel(b.usage?.users_used, b.usage?.users_limit)}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/70 hidden lg:table-cell">{formatTs(b.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </AdminTableScroll>
        )}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[14px] text-equinesync-graphite/70"
               data-testid="admin-facilities-pagination">
            <div>Showing {cursor + 1}–{cursor + items.length} of {total.toLocaleString()}</div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={cursor === 0}
                onClick={() => setCursor(Math.max(0, cursor - 25))}
                data-testid="admin-facilities-prev"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Previous</button>
              <button
                type="button"
                disabled={nextCursor === null}
                onClick={() => setCursor(nextCursor)}
                data-testid="admin-facilities-next"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >Next</button>
            </div>
          </div>
        )}
      </div>

      <AdminFacilityDrawer
        key={openBarnId || "closed"}
        barnId={openBarnId}
        open={!!openBarnId}
        onClose={() => setOpenBarnId(null)}
        onMutated={() => setListTick((t) => t + 1)}
      />
    </div>
  );
}
