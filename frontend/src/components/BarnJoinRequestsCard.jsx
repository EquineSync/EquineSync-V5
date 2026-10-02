// FD-2026-10-02-44: people who signed up on their own and asked to join this
// barn. Management approves or declines; approval moves the account in.
import React, { useCallback, useEffect, useState } from "react";
import { UserPlus } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const label = (v) => String(v || "").replace(/_/g, " ");

export default function BarnJoinRequestsCard({ className = "" }) {
  const [data, setData] = useState(null);
  const load = useCallback(() => api.get("/barn-join-requests").then((r) => setData(r.data)).catch(() => setData(null)), []);
  useEffect(() => { load(); }, [load]);
  if (!data) return null;

  const approve = async (req) => {
    if (!window.confirm(`Let ${req.requester_name} join this barn as ${label(req.role)}?`)) return;
    try { await api.post(`/barn-join-requests/${req.id}/approve`, {}); toast.success("Approved; they are in the barn on their next request"); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not approve"); }
  };
  const decline = async (req) => {
    const reason = window.prompt("Reason (optional, shown to the person)") ?? null;
    if (reason === null) return;
    try { await api.post(`/barn-join-requests/${req.id}/decline`, { reason: reason.trim() || null }); toast.success("Declined"); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not decline"); }
  };

  return (
    <Card className={className} data-testid="barn-join-requests-card">
      <div className="label-eyebrow">Membership</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><UserPlus className="w-5 h-5 text-equine-lilac" /> Requests to join</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">People who signed up on their own and asked to join this barn. They see nothing of the barn until you approve. Staff still join by invitation.</p>
      {data.pending.length === 0 && <div className="text-[12.5px] text-equine-platinum/55 mt-3" data-testid="barn-join-requests-empty">No requests waiting.</div>}
      {data.pending.map((r) => (
        <div key={r.id} className="py-3 hairline flex items-start justify-between gap-3 flex-wrap" data-testid={`barn-join-request-${r.id}`}>
          <div>
            <div className="text-[14px] text-equine-ivory">{r.requester_name} <span className="text-equine-platinum/55 text-[12.5px]">· {label(r.role)} · {r.requester_email}</span></div>
            {r.message && <div className="text-[13px] text-equine-silver/80 mt-1">{r.message}</div>}
            <div className="text-[11.5px] text-equine-platinum/50 mt-1">Asked {fmtDate(r.created_at)}</div>
          </div>
          <div className="flex gap-2">
            <button type="button" onClick={() => approve(r)} className="btn-primary !py-1.5 !px-3 text-[12.5px]" data-testid={`barn-join-approve-${r.id}`}>Approve</button>
            <button type="button" onClick={() => decline(r)} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`barn-join-decline-${r.id}`}>Decline</button>
          </div>
        </div>
      ))}
      {data.answered.length > 0 && (
        <div className="mt-4">
          <div className="label-eyebrow mb-1">Answered</div>
          {data.answered.slice(0, 10).map((r) => (
            <div key={r.id} className="py-2 hairline flex items-center justify-between gap-3 text-[13px] text-equine-platinum/80">
              <span>{r.requester_name} · {label(r.role)}</span><StatusPill tone={r.status === "approved" ? "success" : "neutral"}>{label(r.status)}</StatusPill>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
