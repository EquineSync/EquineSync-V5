import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Plus, Dumbbell, RotateCcw, XCircle, Eye, EyeOff } from "lucide-react";
import { toast } from "sonner";
import { activeBarn, api, fmtDate } from "../lib/api";
import { Card, PageHeader, StatusPill, Empty } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import QuickAddSheet from "../components/QuickAddSheet";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "../components/FinanceRecovery";
import SoftWarning from "../components/SoftWarning";
import TrainingWorkQueue from "../components/TrainingWorkQueue";
import TrainingProgramsLink from "../features/trainingPrograms/TrainingProgramsLink";
import TrainingLogDraft from "../components/TrainingLogDraft";
import { normalizeStaffDirectory, staffOptions } from "../lib/staffDirectory";

function todayISO() {
  return new Date().toISOString().slice(0, 10);
}

// Founder 19d (PR 4): with TRAINING_FEATURES=session_logging_restricted on, a trainer logs only on the horses they may
// log that day. This reads that list for the form's date and hands it to the page, which narrows the Horse choices.
// The server's answer decides; "restricted: false" (switch off, or management) leaves every horse listed.
function LoggableHorses({ date, horseId, ids, fill, requestConfig, onLoad }) {
  useEffect(() => {
    let live = true;
    api.get("/training/loggable-horses", { ...requestConfig, params: date ? { date } : {} })
      .then((r) => { if (live) onLoad(r?.data?.restricted ? { date: r.data.date, ids: r.data.horse_ids || [] } : null); })
      .catch(() => { if (live) onLoad(null); });   // the save still refuses a horse the trainer may not log
    return () => { live = false; };
  }, [date, requestConfig, onLoad]);
  // A horse chosen for another day that this day's list doesn't hold is cleared, so the form never sends a horse the
  // trainer can no longer see. (fill is a new function each render, so it is read through a ref.)
  const fillRef = useRef(fill);
  fillRef.current = fill;
  useEffect(() => {
    if (ids && horseId && !ids.includes(horseId)) fillRef.current({ horse_id: "" });
  }, [ids, horseId]);
  return null;
}

export default function Training() {
  const { user } = useAuth();
  const barn=activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <TrainingWorkspace key={JSON.stringify([user?.id,barn,user?.role])} />;
}
function TrainingWorkspace() {
  const [sessions, setSessions] = useState([]);
  const [horses, setHorses] = useState([]);
  const [staff, setStaff] = useState([]);
  const [addOpen, setAddOpen] = useState(false);
  const [action, setAction] = useState(null);
  const [loggable, setLoggable] = useState(null);   // {date, ids} while the switch restricts this caller, else null

  const scope=useOperationalContext(()=>{setSessions([]);setHorses([]);setStaff([]);setAddOpen(false);setAction(null);setLoggable(null);});
  const {capture,requestConfig}=scope;
  const listGeneration=useRef(0), actionGate=useRef(false);
  const [acting,setActing]=useState(false);
  const load=useCallback(async()=>{const current=capture(),generation=++listGeneration.current;
    try{const r=await api.get("/training",requestConfig);if(current()&&generation===listGeneration.current)setSessions(r.data);}
    catch(err){if(current()&&generation===listGeneration.current)toast.error(err?.response?.data?.detail || "Could not load training sessions");}
  },[capture,requestConfig]);
  useEffect(()=>{load();const current=capture();
    api.get("/horses",requestConfig).then(r=>{if(current())setHorses(r.data);}).catch(()=>{if(current())setHorses([]);});
    api.get("/staff-portal/staff-directory",requestConfig).then(r=>{if(current())setStaff(normalizeStaffDirectory(r.data));}).catch(()=>{if(current())setStaff([]);});
  },[load,capture,requestConfig]);

  const logHorses = useMemo(() => {
    if (!loggable) return horses;
    const ids = new Set(loggable.ids);
    return horses.filter((h) => ids.has(h.id));
  }, [horses, loggable]);

  const fields = useMemo(() => [
    {
      key: "horse_id", label: "Horse", kind: "select", required: true, full: true,
      // With nothing loggable that day there is no option to choose (the note says why), so a required Horse holds the
      // save: "__none__" is never offered as a value that could be sent.
      opts: horses.length === 0
        ? [{ v: "__none__", l: "— No horses yet —" }]
        : logHorses.map((h) => ({ v: h.id, l: h.name })),
    },
    { key: "date", label: "Date", type: "date", required: true },
    { key: "discipline", label: "Discipline", placeholder: "Discipline" },
    { key: "exercises", label: "Exercises", full: true, kind: "textarea", rows: 3,
      placeholder: "Training notes" },
    { key: "notes", label: "Notes", full: true, kind: "textarea", rows: 2 },
    { key: "rating", label: "Rating (1–10)", type: "number", placeholder: "Rating" },
    { key: "homework", label: "Homework" },
  ], [horses, logHorses]);

  const horsesEmpty = horses.length === 0;

  // FD-2026-09-18-02 (F-2): publish or withdraw one session on the owner's ledger.
  const toggleOwnerShare = async (session) => {
    if(scope.locked || actionGate.current)return;
    actionGate.current=true;setActing(true);const current=capture();
    const next = !session.owner_visible;
    try {
      await api.post(`/training/${session.id}/share`, { owner_visible: next },requestConfig);
      if(!current())return;
      toast.success(next ? "Shared with the owner" : "No longer shared with the owner");
      load();
    } catch (err) {
      if(current())toast.error(err?.response?.data?.detail || "Could not change owner sharing");
    }finally{if(current()){actionGate.current=false;setActing(false);}}
  };



  // Soft per-horse-per-day awareness — informational only.
  const renderWarnings = useCallback((form) => {
    if (!form?.horse_id || form.horse_id === "__none__" || !form?.date) return null;
    const clash = sessions.find(
      (s) => s.horse_id === form.horse_id && s.date === form.date,
    );
    if (!clash) return null;
    return (
      <SoftWarning testid="training-add-conflict">
        {`${clash.horse_name || "This horse"} already has training logged for ${fmtDate(form.date)}.`}
      </SoftWarning>
    );
  }, [sessions]);

  if(scope.locked)return <p role="status">This workspace is locked. Sign in again to continue.</p>;
  return (
    <div data-testid="training-page">
      <PageHeader
        eyebrow="Development"
        title="Training Sessions"
        subtitle="Daily rides, exercises, ratings, and homework — across every horse in work."
        action={
          <button
            onClick={() => setAddOpen(true)}
            disabled={horsesEmpty}
            data-testid="training-add-btn"
            className="btn-primary inline-flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed"
            title={horsesEmpty ? "Add a horse first" : ""}
          >
            <Plus className="w-4 h-4" /> Log session
          </button>
        }
      />

      <TrainingProgramsLink user={scope.user} requestConfig={requestConfig} />

      {["admin", "barn_manager", "trainer"].includes(scope.user?.role) && (
        <TrainingWorkQueue user={scope.user} requestConfig={requestConfig} horses={horses} />
      )}

      {sessions.length === 0 ? (
        <Empty>
          <Dumbbell strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No training log entries</div>
          <div className="text-sm text-equine-inkMuted mb-4">Record exercises, ratings, and homework in the training log.</div>
          {!horsesEmpty && (
            <button onClick={() => setAddOpen(true)} data-testid="training-empty-add" className="btn-primary inline-flex items-center gap-2">
              <Plus className="w-4 h-4" /> Add first log entry
            </button>
          )}
        </Empty>
      ) : (
        <Card>
          {sessions.map((t) => {
            const inactive = t.cancelled || t.status === "cancelled";
            return (
            <div key={t.id} data-testid={`training-${t.id}`} className="py-4 hairline">
              <div className="flex items-center justify-between mb-1 gap-3">
                <div className="font-display text-xl text-equine-ivory">{t.horse_name || "—"}</div>
                <div className="flex items-center gap-2 shrink-0">
                  {t.discipline && <StatusPill tone="neutral">{t.discipline}</StatusPill>}
                  {inactive && <StatusPill tone="critical">cancelled</StatusPill>}
                  {t.substitution_state === "substituted" && <StatusPill tone="warning">substituted</StatusPill>}
                  {t.owner_visible && <StatusPill tone="success">shared with owner</StatusPill>}
                </div>
              </div>
              <div className="text-sm text-equine-inkMuted mb-2">
                {fmtDate(t.date)}{t.trainer_name ? ` · ${t.trainer_name}` : ""}
                {t.rating ? ` · ${t.rating}/10` : ""}
              </div>
              {t.exercises && <div className="text-equine-ink text-[15px]">{t.exercises}</div>}
              {t.notes && <div className="text-sm text-equine-inkMuted mt-1.5">Notes: {t.notes}</div>}
              {t.homework && <div className="text-sm text-equine-navy mt-1.5">Homework: {t.homework}</div>}
              {!inactive && (
                <div className="mt-3 flex items-center gap-2">
                  <button
                    type="button"
                    disabled={acting || scope.locked}
                    onClick={() => toggleOwnerShare(t)}
                    className="btn-secondary text-sm !py-2 !px-3 inline-flex items-center gap-1.5"
                    data-testid={`training-share-${t.id}`}
                    aria-pressed={!!t.owner_visible}
                  >
                    {t.owner_visible ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                    {t.owner_visible ? "Unshare from owner" : "Share with owner"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setAction({ type: "substitute", session: t })}
                    className="btn-secondary text-sm !py-2 !px-3 inline-flex items-center gap-1.5"
                    data-testid={`training-substitute-${t.id}`}
                  >
                    <RotateCcw className="w-3.5 h-3.5" /> Substitute
                  </button>
                  <button
                    type="button"
                    onClick={() => setAction({ type: "cancel", session: t })}
                    className="btn-secondary text-sm !py-2 !px-3 inline-flex items-center gap-1.5 text-equine-clay"
                    data-testid={`training-cancel-${t.id}`}
                  >
                    <XCircle className="w-3.5 h-3.5" /> Cancel
                  </button>
                </div>
              )}
            </div>
            );
          })}
        </Card>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Log Training Session"
        eyebrow="Development"
        fields={fields}
        endpoint="/training"
        initialValues={{ date: todayISO() }}
        transform={(form) => ({ ...form, date: form.date || todayISO() })}
        renderWarnings={renderWarnings}
        renderTop={(form, { fill }) => (
          <>
            <LoggableHorses date={form.date} horseId={form.horse_id} fill={fill}
              ids={loggable && loggable.date === form.date ? loggable.ids : null /* only that day's list clears a horse */}
              requestConfig={requestConfig} onLoad={setLoggable} />
            {loggable && (
              <p className="text-sm text-equine-inkMuted mb-3" data-testid="training-add-loggable-note">
                {loggable.ids.length === 0
                  ? `You have no horses you can log on ${fmtDate(loggable.date)}. Ask a horse's lead trainer or barn management to add you.`
                  : `Only the horses you train here on ${fmtDate(loggable.date)} are listed. If one is missing, ask its lead trainer or barn management to add you.`}
              </p>
            )}
            <TrainingLogDraft horseId={form.horse_id} fill={fill} />
          </>
        )}
        submitLabel="Save session"
        testidPrefix="training-add"
        onCreated={load}
      />

      {/* Mobile FAB — log the ride before you forget. Hidden if no horses. */}
      {!horsesEmpty && (
        <button
          type="button"
          onClick={() => setAddOpen(true)}
          className="fab lg:hidden"
          data-testid="training-fab"
          aria-label="Log training session"
        >
          <Plus strokeWidth={1.8} className="w-7 h-7" />
        </button>
      )}
      {action && (
        <TrainingActionSheet key={`${action.session.id}:${action.type}`}
          action={action}
          horses={horses}
          staff={staff}
          onClose={() => setAction(null)}
          onSubmit={() => { setAction(null); load(); }}
        />
      )}
    </div>
  );
}

const TrainingActionSheet = ({ action, horses, staff, onClose, onSubmit }) => {
  const [reason, setReason] = useState("");
  const [substituteTrainerId, setSubstituteTrainerId] = useState("");
  const [substituteHorseId, setSubstituteHorseId] = useState(action.session.horse_id || "");
  const [saving, setSaving] = useState(false);
  const isCancel = action.type === "cancel";
  const privateForm = useMemo(() => ({ reason, substituteTrainerId, substituteHorseId }), [reason, substituteTrainerId, substituteHorseId]);
  const editor = useFinanceEditor({ adapter: "training_action", subjectId: `${action.session.id}:${action.type}`, recordId: action.session.id, form: privateForm,
    emptyForm: { reason: "", substituteTrainerId: "", substituteHorseId: action.session.horse_id || "" }, setForm: value => { setReason(value.reason); setSubstituteTrainerId(value.substituteTrainerId); setSubstituteHorseId(value.substituteHorseId); },
    label: "Training session change", onSuccess: () => onSubmit() });
  const canSubmit = reason.trim().length > 0 && !saving && !editor.disabled;
  const trainerOptions = staffOptions((staff || []).filter((person) => person.role === "trainer"));

  const submit = async (e) => {
    e.preventDefault();
    if (!canSubmit) return;
    setSaving(true);
    await editor.execute(action.type, { target_id: action.session.id, payload: isCancel ? {
      reason: reason.trim(),
      cancelled_at: new Date().toISOString(),
    } : {
      reason: reason.trim(),
      substitute_trainer_id: substituteTrainerId || null,
      substitute_horse_id: substituteHorseId || null,
    } });
    setSaving(false);
  };

  if (editor.locked) return <p>Protected change inputs are locked. Reopen after signing in.</p>;
  return (
    <div className="fixed inset-0 z-[60] flex justify-end" data-testid={`training-${action.type}-sheet`}>
      <div className="absolute inset-0 bg-equine-black/70 backdrop-blur-sm" onClick={() => editor.guardLeave(onClose)} />
      <form onSubmit={submit} className="relative h-full w-full max-w-md bg-equine-card border-l border-equine-hairline shadow-2xl overflow-y-auto px-6 py-6 space-y-4">
        <FinanceRecovery editor={editor} />
        <fieldset disabled={editor.disabled}>
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="label-eyebrow mb-1">Training Workflow</div>
            <h2 className="font-display text-2xl text-equine-ivory">{isCancel ? "Cancel Session" : "Record Substitution"}</h2>
          </div>
          <button type="button" onClick={() => editor.guardLeave(onClose)} className="text-equine-inkMuted hover:text-equine-ivory p-1.5 rounded-md hover:bg-white/[0.05]" aria-label="Close">×</button>
        </div>

        {!isCancel && (
          <div className="grid grid-cols-1 gap-4">
            <label className="block">
              <div className="label-eyebrow mb-1.5">Substitute trainer</div>
              <select value={substituteTrainerId} onChange={(e) => setSubstituteTrainerId(e.target.value)} data-testid="training-substitute-trainer-id" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]">
                <option value="">No trainer change</option>
                {trainerOptions.map((trainer) => <option key={trainer.v} value={trainer.v}>{trainer.l}</option>)}
              </select>
            </label>
            <label className="block">
              <div className="label-eyebrow mb-1.5">Substitute horse</div>
              <select value={substituteHorseId || ""} onChange={(e) => setSubstituteHorseId(e.target.value)} data-testid="training-substitute-horse-id" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]">
                <option value="">No horse change</option>
                {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
              </select>
            </label>
          </div>
        )}

        <label className="block">
          <div className="label-eyebrow mb-1.5">Reason</div>
          <textarea rows={4} value={reason} onChange={(e) => setReason(e.target.value)} data-testid={`training-${action.type}-reason`} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] transition-colors resize-y" />
        </label>
        <div className="sticky bottom-0 -mx-6 px-6 pt-3 pb-1 mt-4 bg-equine-card/95 backdrop-blur-md border-t border-equine-hairline flex items-center justify-end gap-2">
          <button type="button" onClick={() => editor.guardLeave(onClose)} className="btn-secondary tap-44" data-testid={`training-${action.type}-close`}>Close</button>
          <button type="submit" disabled={!canSubmit} className="btn-primary tap-44" data-testid={`training-${action.type}-submit`}>
            {saving ? "Saving..." : isCancel ? "Cancel session" : "Save substitution"}
          </button>
        </div>
        </fieldset>
      </form>
    </div>
  );
};
