/**
 * OwnerClientRequestsCard — requests from vets, farriers and other providers to
 * see the owner's horses (FD-2026-09-28-38 item 3, Phase A). The owner chooses
 * which horses to share and approves, or declines. Nothing is shared until
 * they approve, and access can be withdrawn later from the horse's Ledger
 * access tab.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { UserCheck } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const LABEL = { vet: "veterinarian", farrier: "farrier", other: "care provider" };

// One id per decision attempt, kept until the server answers definitively, so
// a retry after a lost response returns the first outcome instead of a conflict.
function newOperationId() {
  const random = globalThis.crypto?.randomUUID?.();
  return random || `op-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

function RequestRow({ row, horses, onDone }) {
  const [chosen, setChosen] = useState(() => new Set(horses.map((h) => h.id)));
  const [busy, setBusy] = useState(false);
  const attempt = useRef(null);
  const operationFor = (key) => {
    if (!attempt.current || attempt.current.key !== key) attempt.current = { key, id: newOperationId() };
    return attempt.current.id;
  };
  const toggle = (id) => setChosen((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });

  const decide = async (action) => {
    if (action === "approve" && chosen.size === 0) { toast.error("Choose at least one horse to share, or decline."); return; }
    setBusy(true);
    const horseIds = [...chosen];
    const operation_id = operationFor(action === "approve" ? `approve:${[...horseIds].sort().join(",")}` : action);
    try {
      await api.post(`/me/client-requests/${row.id}/${action}`, action === "approve" ? { horse_ids: horseIds, operation_id } : { operation_id });
      attempt.current = null;
      toast.success(action === "approve" ? `${row.provider_name} can now see ${chosen.size} horse${chosen.size === 1 ? "" : "s"}.` : "Request declined.");
      onDone();
    } catch (err) {
      // Keep the id only when the outcome is unknown (no response, or 5xx).
      const status = err?.response?.status;
      if (status && status < 500) attempt.current = null;
      toast.error(err?.response?.data?.detail || "Could not update the request.");
    } finally { setBusy(false); }
  };

  return (
    <div className="rounded-lg border border-equine-hairline bg-equine-soft/55 px-4 py-3" data-testid={`client-request-${row.id}`}>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[13.5px] text-equine-ink">{row.provider_name} <span className="text-equine-inkMuted">· {LABEL[row.provider_category] || LABEL.other}</span></div>
          <div className="text-[12px] text-equine-inkMuted">Asked {fmtDate(row.created_at)} · expires {fmtDate(row.expires_at)}</div>
        </div>
        <StatusPill tone="warning">awaiting your answer</StatusPill>
      </div>
      {row.message && <div className="text-[12.5px] text-equine-inkMuted mt-2 italic" data-testid={`client-request-message-${row.id}`}>"{row.message}"</div>}
      <div className="mt-3 text-[12.5px] text-equine-inkMuted">Share these horses' care records with {row.provider_name}:</div>
      <div className="mt-1 grid grid-cols-1 sm:grid-cols-2 gap-1.5">
        {horses.map((h) => (
          <label key={h.id} className="flex items-center gap-2 text-[13px] text-equine-ink">
            <input type="checkbox" checked={chosen.has(h.id)} onChange={() => toggle(h.id)} data-testid={`client-request-horse-${row.id}-${h.id}`} />
            {h.name || h.id}
          </label>
        ))}
        {horses.length === 0 && <div className="text-[12.5px] text-equine-inkMuted">You have no horses on record to share.</div>}
      </div>
      <div className="flex gap-2 mt-3">
        <button type="button" disabled={busy || horses.length === 0} onClick={() => decide("approve")} className="btn-primary text-[12px] !py-1.5 !px-3 disabled:opacity-40" data-testid={`client-request-approve-${row.id}`}>Approve</button>
        <button type="button" disabled={busy} onClick={() => decide("decline")} className="btn-secondary text-[12px] !py-1.5 !px-3" data-testid={`client-request-decline-${row.id}`}>Decline</button>
      </div>
    </div>
  );
}

export default function OwnerClientRequestsCard({ className = "" }) {
  const [data, setData] = useState(null);
  const load = useCallback(() => {
    api.get("/me/client-requests").then((r) => setData(r.data || { requests: [], horses: [] })).catch(() => setData({ requests: [], horses: [] }));
  }, []);
  useEffect(() => { load(); }, [load]);

  const pending = (data?.requests || []).filter((r) => r.status === "pending");
  if (!data || pending.length === 0) return null;
  return (
    <Card className={className} data-testid="owner-client-requests-card">
      <div className="flex items-center gap-3 mb-4">
        <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center">
          <UserCheck strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
        </div>
        <div>
          <h2 className="font-display text-2xl text-equine-ink">Provider requests</h2>
          <div className="text-[12.5px] text-equine-inkMuted">A provider has asked to see your horses' records. Nothing is shared until you approve, and you choose which horses.</div>
        </div>
      </div>
      <div className="space-y-3">
        {pending.map((row) => <RequestRow key={row.id} row={row} horses={data.horses || []} onDone={load} />)}
      </div>
    </Card>
  );
}
