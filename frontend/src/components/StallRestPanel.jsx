// G1 WS-E (ES-FEAT-CARE-007): a stall-rest order with its reason, restrictions
// and review date; the horse's status follows it. Staff start and end one;
// the owner reads their horse's order and its history.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import { BedDouble } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { restrictionText } from "./CareWatch";
import OwnerReadsHint from "./OwnerReadsHint";
import RehabReviewItems from "./RehabReviewItems";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13.5px]";

export default function StallRestPanel({ horseId, canManage = false, readOnly = false, className = "" }) {
  const [data, setData] = useState(null);
  const [form, setForm] = useState({ reason: "", review_date: "", turnout: "none", hand_walk_minutes: "", restrictions_notes: "" });
  const [ending, setEnding] = useState(false);
  const [endReason, setEndReason] = useState("");
  const [outcome, setOutcome] = useState("returned_to_work");
  const [busy, setBusy] = useState(false);
  // FF-10-R007 slice 2: revising the order's restrictions, offered where the lane answers (CARE_REHAB_LIMITS_ENABLED).
  const [limitsLane, setLimitsLane] = useState(false);
  const [revising, setRevising] = useState(null);

  const startEditor = useCareEditor({ name: "stall_start", subjectId: horseId, form, setForm,
    enabled: canManage && !readOnly, onSuccess: () => load(), label: "Stall-rest instructions", onLock: () => setData(null) });
  const endEditor = useCareEditor({ name: "stall_end", subjectId: horseId, form: { endReason, outcome },
    setForm: saved => { setEndReason(saved.endReason || ""); setOutcome(saved.outcome || "returned_to_work"); },
    enabled: canManage && !readOnly, onSuccess: () => { setEnding(false); return load(); }, label: "Ending stall rest", onRestore: () => setEnding(true) });
  const read = startEditor.read;
  const load = useCallback(() => read(`/horses/${horseId}/stall-rest`).then((r) => setData(r.data)).catch(() => setData(null)), [horseId, read]);
  useEffect(() => { load(); }, [load]);
  const orderId = data?.current?.id;
  useEffect(() => { setRevising(null); }, [orderId]);   // a form for an order that ended never comes back
  if (!data) return null;
  const current = data.current;
  const manage = canManage && !readOnly;

  const start = async (e) => {
    e.preventDefault(); if (startEditor.disabled) return; setBusy(true);
    try {
      const result = await startEditor.execute("start", { ...form, hand_walk_minutes: form.hand_walk_minutes ? Number(form.hand_walk_minutes) : null, review_date: form.review_date || null });
      if (!result) return;
      toast.success("Stall rest started"); setForm({ reason: "", review_date: "", turnout: "none", hand_walk_minutes: "", restrictions_notes: "" }); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not start stall rest"); }
    finally { setBusy(false); }
  };
  const openRevise = () => setRevising({ turnout: current.restrictions?.turnout || "none",
    hand_walk_minutes: current.restrictions?.hand_walk_minutes ? String(current.restrictions.hand_walk_minutes) : "",
    notes: current.restrictions?.notes || "", reason: "" });
  const revise = async () => {
    if (!revising?.reason.trim()) return;
    setBusy(true);
    try {
      await api.patch(`/horses/${horseId}/stall-rest/restrictions`, {
        turnout: revising.turnout, notes: revising.notes, reason: revising.reason.trim(),
        hand_walk_minutes: revising.turnout === "hand_walk" && revising.hand_walk_minutes ? Number(revising.hand_walk_minutes) : null,
        expected_version: current.restrictions_version || 1, order_id: current.id });
      toast.success("Restrictions changed"); setRevising(null); load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(detail?.message || (typeof detail === "string" ? detail : "Could not change the restrictions"));
      if (detail?.code === "restrictions_changed" || detail?.code === "stall_rest_not_active") { setRevising(null); load(); }
    } finally { setBusy(false); }
  };
  const end = async () => {
    if (endEditor.disabled) return;
    setBusy(true);
    try { if (!await endEditor.execute("end", { reason: endReason.trim(), outcome })) return; toast.success("Stall rest ended"); setEnding(false); setEndReason(""); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not end stall rest"); }
    finally { setBusy(false); }
  };

  return (
    <Card className={className} data-testid="stall-rest-panel">
      <div className="flex items-start justify-between gap-3">
        <div><div className="label-eyebrow mb-1">Stall rest</div><h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><BedDouble className="w-5 h-5 text-equine-lilac" /> {current ? "On stall rest" : "Not on stall rest"}</h3></div>
        {current && <StatusPill tone="critical">since {fmtDate(current.started_at)}</StatusPill>}
      </div>
      <CareEditorStatus editor={startEditor} /><CareEditorStatus editor={endEditor} />
      {current ? (
        <div className="mt-3 text-[13.5px]" data-testid="stall-rest-current">
          <div className="text-equine-ivory">{current.reason}</div>
          <div className="text-equine-platinum/70 mt-1" data-testid="stall-rest-restrictions">{restrictionText(current.restrictions)}{current.restrictions_updated_at ? ` · changed ${fmtDate(current.restrictions_updated_at)}` : ""}</div>
          <div className="text-[12.5px] text-equine-platinum/55 mt-1">{current.review_date ? `Review ${fmtDate(current.review_date)} · ` : ""}ordered by {current.started_by_name || "staff"}</div>
          {/* FF-10-R007: a logged step never lifts the order; ending it is its own act. */}
          <p className="text-[12.5px] text-equine-inkMuted mt-1" data-testid="stall-rest-not-cleared">Logging rehab or hand-walking does not end stall rest or certify fitness. Ending it is a separate decision.</p>
          {manage && !ending && !revising && <div className="flex gap-2 mt-3">
            {limitsLane && <button type="button" onClick={openRevise} data-testid="stall-rest-revise" className="btn-secondary text-[12px] !py-2 !px-3">Change restrictions</button>}
            <button type="button" onClick={() => setEnding(true)} data-testid="stall-rest-end" className="btn-secondary text-[12px] !py-2 !px-3">End stall rest</button>
          </div>}
          {manage && revising && (
            <div className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-2" data-testid="stall-rest-revise-form">
              <label className="block"><div className="label-eyebrow mb-1.5">Turnout</div><select autoFocus disabled={busy} value={revising.turnout} onChange={(e) => setRevising({ ...revising, turnout: e.target.value })} data-testid="stall-rest-revise-turnout" className={input}><option value="none">None</option><option value="hand_walk">Hand walk only</option><option value="small_paddock">Small paddock only</option></select></label>
              {revising.turnout === "hand_walk" && <label className="block"><div className="label-eyebrow mb-1.5">Minutes per day</div><input disabled={busy} type="text" inputMode="numeric" value={revising.hand_walk_minutes} onChange={(e) => setRevising({ ...revising, hand_walk_minutes: e.target.value })} data-testid="stall-rest-revise-minutes" className={input} /></label>}
              <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Other restrictions</div><input disabled={busy} value={revising.notes} onChange={(e) => setRevising({ ...revising, notes: e.target.value })} data-testid="stall-rest-revise-notes" className={input} /></label>
              <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Why they change (required)</div><input disabled={busy} value={revising.reason} onChange={(e) => setRevising({ ...revising, reason: e.target.value })} placeholder="Vet recheck, review passed…" data-testid="stall-rest-revise-reason" className={input} /></label>
              <div className="md:col-span-2"><OwnerReadsHint horseId={horseId} /></div>
              <div className="md:col-span-2 flex gap-2"><button type="button" disabled={!revising.reason.trim() || busy} onClick={revise} data-testid="stall-rest-revise-save" className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40">Save new restrictions</button><button type="button" onClick={() => setRevising(null)} className="btn-secondary text-[12px] !py-2 !px-3">Keep them</button></div>
            </div>
          )}
          {manage && ending && (
            <div className="mt-3 space-y-2">
              <select disabled={endEditor.busy || endEditor.pending || endEditor.locked} value={outcome} onChange={(e) => setOutcome(e.target.value)} data-testid="stall-rest-outcome" className={input}><option value="returned_to_work">Returned to work</option><option value="to_rehab">Moves to rehab</option></select>
              <input disabled={endEditor.busy || endEditor.pending || endEditor.locked} value={endReason} onChange={(e) => setEndReason(e.target.value)} placeholder="Why it ends (vet cleared, review passed…)" data-testid="stall-rest-end-reason" className={input} />
              <OwnerReadsHint horseId={horseId} />
              <div className="flex gap-2"><button type="button" disabled={!endReason.trim() || busy || endEditor.disabled} onClick={end} data-testid="stall-rest-end-confirm" className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40">Confirm</button><button type="button" onClick={() => endEditor.guardLeave(() => setEnding(false))} className="btn-secondary text-[12px] !py-2 !px-3">Keep resting</button></div>
            </div>
          )}
        </div>
      ) : manage ? (
        <form onSubmit={start} className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="stall-rest-form">
          <div className="md:col-span-2"><label className="block"><div className="label-eyebrow mb-1.5">Reason (required)</div><input disabled={startEditor.busy || startEditor.pending || startEditor.locked} value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} data-testid="stall-rest-reason" className={input} /></label><OwnerReadsHint horseId={horseId} /></div>
          <label className="block"><div className="label-eyebrow mb-1.5">Turnout</div>
            <select disabled={startEditor.busy || startEditor.pending || startEditor.locked} value={form.turnout} onChange={(e) => setForm({ ...form, turnout: e.target.value })} data-testid="stall-rest-turnout" className={input}><option value="none">None</option><option value="hand_walk">Hand walk only</option><option value="small_paddock">Small paddock only</option></select></label>
          {form.turnout === "hand_walk" && <label className="block"><div className="label-eyebrow mb-1.5">Minutes per day</div><input disabled={startEditor.busy || startEditor.pending || startEditor.locked} type="text" inputMode="numeric" value={form.hand_walk_minutes} onChange={(e) => setForm({ ...form, hand_walk_minutes: e.target.value })} data-testid="stall-rest-minutes" className={input} /></label>}
          <label className="block"><div className="label-eyebrow mb-1.5">Review date</div><input disabled={startEditor.busy || startEditor.pending || startEditor.locked} type="date" value={form.review_date} onChange={(e) => setForm({ ...form, review_date: e.target.value })} data-testid="stall-rest-review" className={input} /></label>
          <div className="md:col-span-2"><label className="block"><div className="label-eyebrow mb-1.5">Other restrictions</div><input disabled={startEditor.busy || startEditor.pending || startEditor.locked} value={form.restrictions_notes} onChange={(e) => setForm({ ...form, restrictions_notes: e.target.value })} placeholder="e.g. no grain, cold hose twice daily" data-testid="stall-rest-notes" className={input} /></label><OwnerReadsHint horseId={horseId} /></div>
          <div className="md:col-span-2 flex justify-end"><button type="submit" disabled={!form.reason.trim() || busy || startEditor.disabled} data-testid="stall-rest-start" className="btn-primary disabled:opacity-40">Start stall rest</button></div>
        </form>
      ) : <div className="text-[13px] text-equine-platinum/60 mt-2">No restrictions in place.</div>}
      {manage && <RehabReviewItems horseId={horseId} className="mt-4" onAvailable={setLimitsLane} />}
      {data.history?.length > 0 && (
        <div className="mt-4" data-testid="stall-rest-history">
          <div className="label-eyebrow mb-1.5">Past orders</div>
          {data.history.map((h) => (
            <div key={h.id} className="py-1.5 hairline text-[12.5px] text-equine-platinum/70">{fmtDate(h.started_at)} to {fmtDate(h.ended_at)} · {h.reason} · ended: {h.end_reason}{h.outcome === "to_rehab" ? " (to rehab)" : ""}</div>
          ))}
        </div>
      )}
    </Card>
  );
}
