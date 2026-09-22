// G1 WS-E care (ES-FEAT-CARE-017 missed care, -007 stall rest) on Today:
// what was not done and needs a word from a manager, and which horses are
// on stall rest with their restrictions, so nobody turns one out.
import React, { useCallback, useEffect, useState } from "react";
import { AlertOctagon, BedDouble } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, fmtTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13px]";
const humanize = (v) => String(v || "").replace(/_/g, " ");
export const restrictionText = (r) => {
  if (!r) return "";
  const turnout = r.turnout === "none" ? "no turnout" : r.turnout === "hand_walk" ? `hand walk ${r.hand_walk_minutes || "?"} min/day` : r.turnout === "small_paddock" ? "small paddock only" : humanize(r.turnout);
  return [turnout, r.notes].filter(Boolean).join(" · ");
};

export default function CareWatch() {
  const { user } = useAuth();
  const canAck = ["admin", "barn_manager", "trainer"].includes(user?.role);
  const [misses, setMisses] = useState([]);
  const [orders, setOrders] = useState([]);
  const [ackFor, setAckFor] = useState(null);
  const [reason, setReason] = useState("");
  const [action, setAction] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => Promise.all([
    api.get("/care/missed").then((r) => r.data?.misses || []).catch(() => []),
    api.get("/care/stall-rest").then((r) => r.data?.orders || []).catch(() => []),
  ]).then(([m, o]) => { setMisses(m); setOrders(o); }), []);
  useEffect(() => { load(); }, [load]);

  const acknowledge = async (miss) => {
    if (!reason.trim() || !action.trim()) return;
    setBusy(true);
    try {
      await api.post(`/care/missed/${miss.id}/acknowledge`, { reason: reason.trim(), action_taken: action.trim() });
      toast.success("Missed care acknowledged");
      setAckFor(null); setReason(""); setAction(""); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not acknowledge"); }
    finally { setBusy(false); }
  };

  if (misses.length === 0 && orders.length === 0) return null;
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-6" data-testid="care-watch">
      {misses.length > 0 && (
        <Card hover={false} data-testid="care-missed-card">
          <div className="label-eyebrow mb-1 flex items-center gap-2"><AlertOctagon className="w-3.5 h-3.5 text-equine-clay" /> Missed care</div>
          <div className="text-[12.5px] text-equine-platinum/60 mb-2">Tasks whose window closed without being done. A manager or trainer records why and what was done about it.</div>
          {misses.map((m) => (
            <div key={m.id} className="py-2 hairline" data-testid={`care-miss-${m.id}`}>
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-equine-ivory text-[13.5px] truncate">{m.task_title || humanize(m.category)}{m.horse_names?.length ? ` · ${m.horse_names.join(", ")}` : ""}</div>
                  <div className="text-[12px] text-equine-platinum/55">Due {fmtDate(m.scheduled_at)} {fmtTime(m.scheduled_at)} · missed {fmtDate(m.missed_at)} {fmtTime(m.missed_at)}</div>
                </div>
                {canAck && ackFor !== m.id && <button type="button" onClick={() => { setAckFor(m.id); setReason(""); setAction(""); }} data-testid={`care-miss-ack-${m.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3 whitespace-nowrap">Acknowledge</button>}
              </div>
              {canAck && ackFor === m.id && (
                <div className="mt-2 space-y-2">
                  <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why it was missed" data-testid={`care-miss-reason-${m.id}`} className={input} />
                  <input value={action} onChange={(e) => setAction(e.target.value)} placeholder="What was done about it" data-testid={`care-miss-action-${m.id}`} className={input} />
                  <div className="flex gap-2">
                    <button type="button" disabled={!reason.trim() || !action.trim() || busy} onClick={() => acknowledge(m)} data-testid={`care-miss-confirm-${m.id}`} className="btn-primary text-[12px] !py-1.5 !px-3 disabled:opacity-40">Record</button>
                    <button type="button" onClick={() => setAckFor(null)} className="btn-secondary text-[12px] !py-1.5 !px-3">Cancel</button>
                  </div>
                </div>
              )}
            </div>
          ))}
        </Card>
      )}
      {orders.length > 0 && (
        <Card hover={false} data-testid="care-stall-rest-card">
          <div className="label-eyebrow mb-1 flex items-center gap-2"><BedDouble className="w-3.5 h-3.5 text-equine-lilac" /> On stall rest</div>
          {orders.map((o) => (
            <div key={o.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`care-stall-rest-${o.horse_id}`}>
              <div className="min-w-0">
                <div className="text-equine-ivory text-[13.5px]">{o.horse_name || o.horse_id}</div>
                <div className="text-[12px] text-equine-platinum/60">{restrictionText(o.restrictions)}{o.review_date ? ` · review ${fmtDate(o.review_date)}` : ""}</div>
                <div className="text-[12px] text-equine-platinum/45">{o.reason}</div>
              </div>
              <StatusPill tone="critical">stall rest</StatusPill>
            </div>
          ))}
        </Card>
      )}
    </div>
  );
}
