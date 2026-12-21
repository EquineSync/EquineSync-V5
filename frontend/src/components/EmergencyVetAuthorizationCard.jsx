// G1 WS-E (HLF-116): the owner's standing emergency veterinary authorization
// for their horse. The owner writes it; staff read it on the incident.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import { Stethoscope } from "lucide-react";
import { toast } from "sonner";
import { fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import VetDisclaimerGate from "./VetDisclaimerGate";
import { ProceduresFields, ProceduresView, procedureForm, withProcedures } from "./EmergencyProcedures";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[15px]";
// A site can briefly serve a newer frontend with the previous API. Its stale
// shape includes the former owner's instructions; discard those before display or editing.
export const effectiveAuthorization = a => {
  if (!a || !["lapsed", "set_before_owner_change"].includes(a.state)) return a;
  const confirmed = a.state === "lapsed" && a.owner_change_confirmed === true;
  return {
    horse_id: a.horse_id, can_edit: a.can_edit, state: "lapsed", set: false,
    owner_change_confirmed: confirmed, owner_changed_at: confirmed ? a.owner_changed_at : null,
    ...(a.clause_choice_offered === true ? { clause_choice_offered: true } : {}),   // the choice is the new owner's to make
    ...(a.vet_lists_offered === true ? { vet_lists_offered: true } : {}),           // so are the lists, never the old ones
    ...(a.procedures_offered === true ? { procedures_offered: true } : {}),         // and the procedure approvals
  };
};

// #1588: the owner's lists of vets staff may call and vets staff must never call. They are offered while
// CARE_EMERGENCY_VET_LISTS_ENABLED is on (the read says vet_lists_offered); a list already stored shows whatever the switch
// says, to everyone who reads the record but a provider, who reads no excluded list (backend/core/emergency_vet_lists.py).
export const VET_CAP = 10;
export const VET_LISTS = [
  { key: "approved_vets", id: "approved", title: "Approved Vets", staff: "Approved Vets", hint: "Vets staff may call. Each needs a phone number, so staff can call them." },
  { key: "excluded_vets", id: "excluded", title: "Excluded Vets", staff: "Excluded Vets, Never Call", hint: "Vets staff must never call. A phone number is optional." },
];
const VET_FIELDS = [["name", "Name"], ["practice", "Practice"], ["phone", "Phone"]];
export const vetLine = (v) => [v?.name, v?.practice, v?.phone].filter(Boolean).join(" · ");
const vetRow = (v) => ({ name: v?.name || "", practice: v?.practice || "", phone: v?.phone || "" });
const filled = (v) => VET_FIELDS.some(([k]) => String(v?.[k] || "").trim());
// What a save sends: while the lists are offered, each list the form holds, without its empty rows; otherwise no list at
// all, a restored draft's included. The server keeps a list not sent as stored, so a draft from before they were offered
// erases none.
export const withVetLists = (form, offered) => ({
  ...Object.fromEntries(Object.entries(form).filter(([k]) => !VET_LISTS.some((l) => l.key === k))),
  ...(offered ? Object.fromEntries(VET_LISTS.filter((l) => Array.isArray(form[l.key])).map((l) => [l.key, form[l.key].filter(filled)])) : {}),
});

function VetListFields({ list, rows, disabled, onChange }) {
  const put = (i, k, value) => onChange(rows.map((r, j) => (j === i ? { ...r, [k]: value } : r)));
  const full = rows.length >= VET_CAP;
  return (
    <fieldset className="md:col-span-2" data-testid={`emergency-authorization-${list.id}-vets`}>
      <legend className="label-eyebrow mb-1">{list.title}</legend>
      <div className="text-sm text-equine-inkMuted mb-2">{list.hint}</div>
      {rows.map((r, i) => (
        <div key={i} className="grid grid-cols-1 md:grid-cols-[1fr_1fr_1fr_auto] gap-2 mb-2">
          {VET_FIELDS.map(([k, label]) => (
            <input key={k} disabled={disabled} value={r[k]} onChange={(e) => put(i, k, e.target.value)}
              aria-label={`${list.title} ${i + 1}: ${label}`} placeholder={k === "phone" && list.id === "excluded" ? "Phone (optional)" : label}
              data-testid={`emergency-authorization-${list.id}-vet-${i}-${k}`} className={`${input} placeholder:text-equine-inkMuted`} />
          ))}
          <button type="button" disabled={disabled} onClick={() => onChange(rows.filter((_, j) => j !== i))} aria-label={`Remove ${list.title} ${i + 1}`}
            data-testid={`emergency-authorization-${list.id}-vet-${i}-remove`} className="btn-secondary text-sm !py-2 !px-3 min-h-[44px] disabled:opacity-50">Remove</button>
        </div>
      ))}
      <button type="button" disabled={disabled || full} onClick={() => onChange([...rows, vetRow()])}
        data-testid={`emergency-authorization-${list.id}-add`} className="btn-secondary text-sm !py-2 !px-3 min-h-[44px] disabled:opacity-50">Add Vet</button>
      {full && <div className="text-sm text-equine-inkMuted mt-1">{list.title} holds at most {VET_CAP} vets.</div>}
    </fieldset>
  );
}

// #1597 paragraph 10, while CARE_EMERGENCY_CLAUSE_ENABLED is on (the read says clause_choice_offered): which emergency
// care clause applies where the horse's barn and its trainer both have one. The owner chooses; none chosen, the trainer's.
export const clauseLine = (a) => {
  const which = a?.clause_applies === "barn" ? "the barn's" : "the trainer's";
  const why = ["barn", "trainer"].includes(a?.clause_applies) ? "the owner's choice" : "the owner hasn't chosen";
  return `Where the barn and the trainer both have an emergency care clause for this horse, ${which} applies: ${why}.`;
};

export const authorizationSummary = (a) => {
  if (a?.state === "lapsed") {
    return a.owner_change_confirmed
      ? "The new owner must set their own authorization. Reach the current owner before treatment."
      : "The owner needs to set a fresh authorization. Reach the current owner before treatment.";
  }
  if (!a || !a.set) return "No Authorization Record on file: reach the owner before the vet treats.";
  if (!a.authorized) return "The owner has not authorized treatment without being reached first.";
  return `Authorized up to ${a.currency || "USD"} ${Number(a.max_amount || 0).toLocaleString()}${a.call_owner_first ? ", try the owner first" : ", no need to reach the owner first"}${a.conditions ? ` · ${a.conditions}` : ""}`;
};

// FF-10-R009: the read failed (the server answered with an error, or the request never got an answer). A refusal (403/404)
// is not a failure, and nor is the editor's own context changing (a lock or another barn), which throws a plain error.
export const readFailed = (err) => (err?.response ? ![403, 404].includes(err.response.status) : Boolean(err?.isAxiosError || err?.request));

// FF-10-R008, where CARE_EMERGENCY_AUTHORITY_ENABLED is on (the read then carries `state`): who set it and in what
// capacity for a currently effective instruction.
const SET_AS = { owner: " as the owner", guardian: " as the owner's guardian" };
export const setByLine = (a) => `Set ${fmtDate(a.updated_at)} by ${a.updated_by_name || "someone no longer named"}${SET_AS[a.set_as] || ""}`;

export default function EmergencyVetAuthorizationCard({ horseId, className = "" }) {
  const [data, setData] = useState(null);
  const [unloaded, setUnloaded] = useState(false);   // FF-10-R009: a failed read says so; a refusal (403/404) shows nothing
  const [retrying, setRetrying] = useState(false);   // one read again at a time: two at once could answer out of order
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({});
  const [busy, setBusy] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [justSaved, setJustSaved] = useState(false);
  const editor = useCareEditor({ name: "emergency", subjectId: horseId, form, setForm,
    enabled: Boolean(data?.can_edit), label: "Authorization Record",
    onSuccess: async () => { await load(); setEditing(false); setReviewed(false); setJustSaved(true); }, onRestore: () => { setEditing(true); setReviewed(false); setJustSaved(false); }, onLock: () => { setData(null); setUnloaded(false); setEditing(false); } });
  const read = editor.read;
  const load = useCallback(() => read(`/horses/${horseId}/emergency-authorization`)
    .then((r) => { setData(effectiveAuthorization(r.data)); setUnloaded(false); })
    .catch((err) => { setData(null); setUnloaded(readFailed(err)); }), [horseId, read]);
  useEffect(() => { load(); }, [load]);
  if (!data && unloaded) return (
    <Card className={className} data-testid="emergency-authorization-unloaded">
      <div className="label-eyebrow mb-1">Emergency Vet</div>
      <p role="alert" className="text-[15px] text-equine-clay">
        Your Authorization Record could not be loaded, so it may still be on file. Check your connection and try again.
      </p>
      <button type="button" disabled={retrying} onClick={async () => { setRetrying(true); try { await load(); } finally { setRetrying(false); } }}
        className="btn-secondary text-sm !py-2 !px-3 mt-3 min-h-[44px] disabled:opacity-50">{retrying ? "Trying again…" : "Try again"}</button>
    </Card>
  );
  if (!data) return null;
  // "ready" means nothing is held. A saved authorization keeps its private copy, and saying so straight after the save would
  // read as if it hadn't happened; any other time a closed card can hold a draft someone kept on purpose, which is theirs to see.
  const status = editor.recovery?.status;
  const settled = !editing && (status === "ready" || (justSaved && ["account", "device"].includes(status))) && !editor.recovery?.error
    && !editor.recovery?.retainedCopies && !editor.pending && !editor.error && !editor.sourceError && !editor.noticeRepair && !editor.sourceReview;
  const begin = () => { setJustSaved(false); setReviewed(false); setForm({ authorized: data.authorized ?? true, max_amount: data.max_amount ?? "", call_owner_first: data.call_owner_first ?? true, conditions: data.conditions || "", preferred_vet: data.preferred_vet || "", preferred_vet_phone: data.preferred_vet_phone || "", notes: data.notes || "", ...(data.clause_choice_offered ? { clause_applies: data.clause_applies ?? null } : {}), ...(data.vet_lists_offered ? Object.fromEntries(VET_LISTS.map((l) => [l.key, (data[l.key] || []).map(vetRow)])) : {}), ...(data.procedures_offered ? procedureForm(data) : {}) }); setEditing(true); };
  const save = async (e) => {
    e.preventDefault(); if (editor.disabled || !reviewed) return; setBusy(true);
    try { const r = await editor.execute("save", withProcedures(withVetLists(form, data.vet_lists_offered === true), data.procedures_offered === true)); if (!r) return; await load(); setEditing(false); toast.success("Authorization Record saved"); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not save"); }
    finally { setBusy(false); }
  };
  // #1588: the record shows once the person has agreed to its disclaimer; until then its heading does, with Read and
  // Agree. Nothing opens over the owner's horse page by itself, so the rest of the page stays in use.
  const heading = <div><div className="label-eyebrow mb-1">Emergency Vet</div><h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Stethoscope className="w-5 h-5 text-equine-lilac" /> Authorization Record</h3></div>;
  return (
    <VetDisclaimerGate testid="emergency-authorization-disclaimer" auto={false}
      frame={(inner) => <Card className={className} data-testid="emergency-authorization-gated">{heading}<div className="mt-3">{inner}</div></Card>}>
    <Card className={className} data-testid="emergency-authorization-card">
      <div className="flex items-start justify-between gap-3">
        {heading}
        {data.set && <StatusPill tone={data.authorized ? "success" : "warning"}>{data.authorized ? "authorized" : "reach owner first"}</StatusPill>}
      </div>
      {!settled && <CareEditorStatus editor={editor} />}
      {!editing ? (
        <div className="mt-3 text-[15px]">
          <div className="text-equine-ivory" data-testid="emergency-authorization-summary">{authorizationSummary(data)}</div>
          {data.preferred_vet && <div className="text-equine-inkMuted mt-1">Preferred vet: {data.preferred_vet}{data.preferred_vet_phone ? ` · ${data.preferred_vet_phone}` : ""}</div>}
          {data.notes && <div className="text-equine-inkMuted mt-1">{data.notes}</div>}
          {VET_LISTS.map((l) => (data[l.key]?.length ? (
            <div key={l.key} className="mt-2" data-testid={`emergency-authorization-${l.id}-list`}>
              <div className="label-eyebrow mb-0.5">{l.title}</div>
              <ul className="text-equine-inkMuted">{data[l.key].map((v, i) => <li key={i}>{vetLine(v)}</li>)}</ul>
            </div>
          ) : null))}
          <ProceduresView data={data} />
          {data.clause_choice_offered && data.set && <div className="text-equine-inkMuted mt-1" data-testid="emergency-authorization-clause">{clauseLine(data)}</div>}
          {data.updated_at && <div className="text-sm text-equine-inkMuted mt-1" data-testid="emergency-authorization-set-by">{data.state ? setByLine(data) : `Set ${fmtDate(data.updated_at)} by ${data.updated_by_name}`}</div>}
          {data.state === "lapsed" && data.owner_changed_at && (
            <p className="text-sm text-equine-clay mt-2" data-testid="emergency-authorization-stale">
              Ownership changed on {fmtDate(data.owner_changed_at)}.
            </p>
          )}
          {data.can_edit && <button type="button" onClick={begin} data-testid="emergency-authorization-edit" className="btn-secondary text-sm !py-2 !px-3 mt-3">{data.set ? "Update" : "Set authorization"}</button>}
        </div>
      ) : (
        <form onSubmit={save} className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="emergency-authorization-form">
          <label className="flex items-center gap-2 text-[15px] text-equine-ivory md:col-span-2"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={!!form.authorized} onChange={(e) => setForm({ ...form, authorized: e.target.checked })} data-testid="emergency-authorization-authorized" /> The barn may authorize emergency treatment before reaching me</label>
          <label className="block"><div className="label-eyebrow mb-1.5">Up to (USD)</div><input disabled={editor.busy || editor.pending || editor.locked} type="text" inputMode="decimal" value={form.max_amount} onChange={(e) => setForm({ ...form, max_amount: e.target.value })} data-testid="emergency-authorization-amount" className={input} /></label>
          <label className="flex items-end gap-2 text-sm text-equine-inkMuted pb-3"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={!!form.call_owner_first} onChange={(e) => setForm({ ...form, call_owner_first: e.target.checked })} data-testid="emergency-authorization-call-first" /> Try to reach me first</label>
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Conditions</div><input disabled={editor.busy || editor.pending || editor.locked} value={form.conditions} onChange={(e) => setForm({ ...form, conditions: e.target.value })} placeholder="e.g. colic or laceration; no surgery without me" data-testid="emergency-authorization-conditions" className={input} /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Preferred vet</div><input disabled={editor.busy || editor.pending || editor.locked} value={form.preferred_vet} onChange={(e) => setForm({ ...form, preferred_vet: e.target.value })} className={input} /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Vet phone</div><input disabled={editor.busy || editor.pending || editor.locked} value={form.preferred_vet_phone} onChange={(e) => setForm({ ...form, preferred_vet_phone: e.target.value })} className={input} /></label>
          {data.clause_choice_offered && (
            <fieldset className="md:col-span-2" data-testid="emergency-authorization-clause-choice">
              <legend className="label-eyebrow mb-1.5">Where your barn and your trainer both have an emergency care clause for this horse, which applies?</legend>
              <div className="flex flex-wrap gap-4">
                {[["trainer", "The trainer's"], ["barn", "The barn's"]].map(([value, text]) => (
                  <label key={value} className="flex items-center gap-2 text-[15px] text-equine-ivory">
                    <input disabled={editor.busy || editor.pending || editor.locked} type="radio" name="clause_applies" checked={form.clause_applies === value}
                      onChange={() => setForm({ ...form, clause_applies: value })} data-testid={`emergency-authorization-clause-${value}`} /> {text}
                  </label>
                ))}
              </div>
              <div className="text-sm text-equine-inkMuted mt-1">If you choose neither, the trainer's applies.</div>
            </fieldset>
          )}
          {data.vet_lists_offered && VET_LISTS.map((l) => (
            <VetListFields key={l.key} list={l} rows={form[l.key] || []} disabled={editor.busy || editor.pending || editor.locked}
              onChange={(rows) => setForm({ ...form, [l.key]: rows })} />
          ))}
          {data.procedures_offered && <ProceduresFields form={form} setForm={setForm} disabled={editor.busy || editor.pending || editor.locked} />}
          <label className="md:col-span-2 flex items-center gap-2"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={reviewed} onChange={e => setReviewed(e.target.checked)} /> I reviewed this authorization and want to save it.</label>
          <div className="md:col-span-2 flex justify-end gap-2"><button type="button" onClick={() => editor.guardLeave(() => setEditing(false))} className="btn-secondary">Cancel</button><button type="submit" disabled={busy || editor.disabled || !reviewed} data-testid="emergency-authorization-save" className="btn-primary disabled:opacity-50">Save</button></div>
        </form>
      )}
    </Card>
    </VetDisclaimerGate>
  );
}
