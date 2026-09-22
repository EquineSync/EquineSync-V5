// G1 WS-E (ES-FEAT-IDENTITY-012): delegation. Hand a named capability to a
// named barn member for a window, with a reason; revoke it early; see what
// has been delegated to you.
import React, { useCallback, useEffect, useState } from "react";
import { UserCheck } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { normalizeStaffDirectory, staffLabel } from "../lib/staffDirectory";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
const humanize = (v) => String(v || "").replace(/[:_]/g, " ");

export default function DelegationCard({ className = "" }) {
  const [data, setData] = useState(null);
  const [staff, setStaff] = useState([]);
  const [form, setForm] = useState({ to_user_id: "", capabilities: [], ends_at: "", reason: "" });
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.get("/delegations").then((r) => setData(r.data)).catch(() => setData(null)), []);
  useEffect(() => { load(); api.get("/staff-portal/staff-directory").then((r) => setStaff(normalizeStaffDirectory(r.data))).catch(() => setStaff([])); }, [load]);
  if (!data) return null;

  const submit = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      await api.post("/delegations", { to_user_id: form.to_user_id, capabilities: form.capabilities, ends_at: new Date(form.ends_at).toISOString(), reason: form.reason.trim() });
      toast.success("Delegated; it applies on their next request"); setForm({ to_user_id: "", capabilities: [], ends_at: "", reason: "" }); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not delegate"); }
    finally { setBusy(false); }
  };
  const revoke = async (d) => {
    const why = window.prompt("Why is this delegation revoked?");
    if (!why || !why.trim()) return;
    try { await api.post(`/delegations/${d.id}/revoke`, { reason: why.trim() }); toast.success("Revoked"); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not revoke"); }
  };
  const toggle = (c) => setForm((f) => ({ ...f, capabilities: f.capabilities.includes(c) ? f.capabilities.filter((x) => x !== c) : [...f.capabilities, c] }));

  return (
    <Card className={className} data-testid="delegation-card">
      <div className="label-eyebrow">Cover</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><UserCheck className="w-5 h-5 text-equine-lilac" /> Delegation</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">Hand one of your capabilities to a named person for a window, with a reason. It applies on their next request and ends on the date or when you revoke it. Nothing here changes anyone's role.</p>
      {data.active_for_me.length > 0 && <div className="mt-3 text-[13px] text-equine-ivory" data-testid="delegation-active-for-me">Delegated to you now: {data.active_for_me.map(humanize).join(", ")}</div>}
      {data.can_delegate && (
        <form onSubmit={submit} className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="delegation-form">
          <label className="block"><div className="label-eyebrow mb-1.5">To</div>
            <select value={form.to_user_id} onChange={(e) => setForm({ ...form, to_user_id: e.target.value })} data-testid="delegation-to" className={input}><option value="">Choose a person…</option>{staff.map((p) => <option key={p.id} value={p.id}>{staffLabel(p)}</option>)}</select></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Until</div><input type="datetime-local" value={form.ends_at} onChange={(e) => setForm({ ...form, ends_at: e.target.value })} data-testid="delegation-until" className={input} /></label>
          <div className="md:col-span-2 flex flex-wrap gap-3">
            {data.delegable_capabilities.map((c) => <label key={c} className="flex items-center gap-1.5 text-[12.5px] text-equine-platinum/80"><input type="checkbox" checked={form.capabilities.includes(c)} onChange={() => toggle(c)} data-testid={`delegation-cap-${c}`} /> {humanize(c)}</label>)}
          </div>
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Reason (required)</div><input value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} data-testid="delegation-reason" className={input} /></label>
          <div className="md:col-span-2 flex justify-end"><button type="submit" disabled={!form.to_user_id || !form.capabilities.length || !form.ends_at || !form.reason.trim() || busy} data-testid="delegation-submit" className="btn-primary disabled:opacity-40">Delegate</button></div>
        </form>
      )}
      {data.delegations.length > 0 && (
        <div className="mt-4" data-testid="delegation-list">
          {data.delegations.map((d) => (
            <div key={d.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`delegation-${d.id}`}>
              <div className="min-w-0 text-[13px]">
                <div className="text-equine-ivory">{d.from_name} → {d.to_name}: {d.capabilities.map(humanize).join(", ")}</div>
                <div className="text-equine-platinum/55 text-[12px]">{fmtDate(d.starts_at)} to {fmtDate(d.ends_at)} · {d.reason}{d.status === "revoked" ? ` · revoked: ${d.revoke_reason}` : ""}</div>
              </div>
              <div className="flex items-center gap-2">
                <StatusPill tone={d.live ? "success" : d.status === "revoked" ? "critical" : "neutral"}>{d.live ? "live" : d.status === "active" ? "scheduled or ended" : d.status}</StatusPill>
                {d.status === "active" && <button type="button" onClick={() => revoke(d)} data-testid={`delegation-revoke-${d.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3">Revoke</button>}
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
