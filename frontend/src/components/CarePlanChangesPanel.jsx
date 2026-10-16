// G1 WS-E (ES-FEAT-CARE-016): a care-plan change with a reason and an
// effective date; the values it replaced stay on the record. Staff see the
// values; the owner sees which fields changed, when and why.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import { ClipboardList } from "lucide-react";
import { toast } from "sonner";
import { fmtDate } from "../lib/api";
import { Card } from "./Primitives";

const SECTIONS = { feeding: "Feeding", hay_access: "Hay", turnout: "Turnout", stall_bedding: "Stall & bedding", handling_behavior: "Behavior & handling", riding_training: "Riding & training" };
const FIELDS = {
  feeding: ["grain_feed_type", "amount_value", "amount_unit", "schedule", "supplements", "meds_with_feed", "special_handling_notes"],
  hay_access: ["hay_type", "quantity_per_feeding", "quantity_value", "quantity_unit", "access_type", "slow_feeder_used"],
  turnout: ["schedule", "pasture_paddock_assignment", "turnout_group", "buddies", "required_apparel"],
  stall_bedding: ["bedding_type", "bedding_depth_preference", "muck_schedule", "stall_safety_notes"],
  handling_behavior: ["handling_notes", "staff_only_warnings"],
  riding_training: ["exercise_restrictions", "weekly_work_plan", "conditioning_plan"],
};
const humanize = (v) => String(v || "").replace(/_/g, " ");
const show = (v) => (v == null || v === "" ? "—" : Array.isArray(v) ? v.join(", ") : typeof v === "object" ? JSON.stringify(v) : String(v));
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13.5px]";

export default function CarePlanChangesPanel({ horseId, canEdit = false, ownerView = false, className = "" }) {
  const [data, setData] = useState(null);
  const [section, setSection] = useState("feeding");
  const [field, setField] = useState("grain_feed_type");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [effective, setEffective] = useState("");
  const [notify, setNotify] = useState(true);
  const [busy, setBusy] = useState(false);

  const editor = useCareEditor({ name: "plan_change", subjectId: horseId,
    form: { section, field, value, reason, effective, notify },
    setForm: saved => { setSection(saved.section || "feeding"); setField(saved.field || "grain_feed_type"); setValue(saved.value || ""); setReason(saved.reason || ""); setEffective(saved.effective || ""); setNotify(false); },
    enabled: canEdit && !ownerView, label: "Care-plan change", onSuccess: () => load(), onLock: () => setData(null) });
  const read = editor.read;
  const load = useCallback(() => read(`/horse-ledger/${horseId}/care-plan-changes`).then((r) => setData(r.data)).catch(() => setData({ changes: [] })), [horseId, read]);
  useEffect(() => { load(); }, [load]);
  const fields = FIELDS[section] || [];

  const submit = async (e) => {
    e.preventDefault(); if (!reason.trim() || editor.disabled) return; setBusy(true);
    try {
      const result = await editor.execute("save", { sections: { [section]: { [field]: value } }, reason: reason.trim(), effective_date: effective || null, notify_owner: notify });
      if (!result) return;
      toast.success(notify ? "Care plan changed; the owner has been told" : "Care plan changed");
      setValue(""); setReason(""); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not record the change"); }
    finally { setBusy(false); }
  };

  const changes = data?.changes || [];
  return (
    <Card className={className} data-testid="care-plan-changes">
      <div className="label-eyebrow mb-1">Care plan</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><ClipboardList className="w-5 h-5 text-equine-lilac" /> Care-plan changes</h3>
      <p className="text-[12.5px] text-equine-platinum/60 mt-1 mb-3">{ownerView ? "Changes the barn made to your horse's routine, with the reason and the date they took effect." : "A change with its reason and effective date; what it replaced stays on the record, and the owner can be told."}</p>
      <CareEditorStatus editor={editor} />
      {canEdit && !ownerView && (
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4" data-testid="care-plan-change-form">
          <label className="block"><div className="label-eyebrow mb-1.5">Section</div><select disabled={editor.busy || editor.pending || editor.locked} value={section} onChange={(e) => { setSection(e.target.value); setField((FIELDS[e.target.value] || [])[0]); }} data-testid="care-plan-section" className={input}>{Object.entries(SECTIONS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Field</div><select disabled={editor.busy || editor.pending || editor.locked} value={field} onChange={(e) => setField(e.target.value)} data-testid="care-plan-field" className={input}>{fields.map((f) => <option key={f} value={f}>{humanize(f)}</option>)}</select></label>
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">New value</div><input disabled={editor.busy || editor.pending || editor.locked} value={value} onChange={(e) => setValue(e.target.value)} data-testid="care-plan-value" className={input} /></label>
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Reason (required)</div><input disabled={editor.busy || editor.pending || editor.locked} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="care-plan-reason" className={input} /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Effective from</div><input disabled={editor.busy || editor.pending || editor.locked} type="date" value={effective} onChange={(e) => setEffective(e.target.value)} data-testid="care-plan-effective" className={input} /></label>
          <div className="flex items-end gap-3">
            <label className="flex items-center gap-2 text-[12.5px] text-equine-platinum/70 pb-2"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} data-testid="care-plan-notify" /> Tell the owner</label>
            <button type="submit" disabled={!reason.trim() || busy || editor.disabled} data-testid="care-plan-submit" className="btn-primary flex-1 disabled:opacity-40">Record change</button>
          </div>
        </form>
      )}
      {changes.length === 0 ? <div className="text-[13px] text-equine-platinum/60" data-testid="care-plan-changes-empty">No care-plan changes recorded.</div> : changes.map((c) => (
        <div key={c.id} className="py-3 hairline" data-testid={`care-plan-change-${c.id}`}>
          {ownerView ? (
            <div className="text-equine-ivory text-[13.5px]">{Object.entries(c.fields || {}).map(([s, ks]) => `${SECTIONS[s] || humanize(s)}: ${ks.map(humanize).join(", ")}`).join(" · ")}</div>
          ) : Object.entries(c.sections || {}).map(([s, body]) => Object.entries(body).map(([k, v]) => (
            <div key={`${s}.${k}`} className="text-equine-ivory text-[13.5px]"><span className="text-equine-platinum/55">{SECTIONS[s] || humanize(s)} · {humanize(k)}:</span> <span className="line-through text-equine-platinum/50">{show(c.previous?.[s]?.[k])}</span> → {show(v)}</div>
          )))}
          <div className="text-[12.5px] text-equine-platinum/60 mt-0.5">From {fmtDate(c.effective_date)} · {c.reason}{c.created_by_name ? ` · by ${c.created_by_name}` : ""}{!ownerView && c.owner_update_id ? " · owner told" : ""}</div>
        </div>
      ))}
    </Card>
  );
}
