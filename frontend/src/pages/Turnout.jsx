import React, { useEffect, useRef, useState } from "react";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { CheckCircle2, Trees, Sunrise, Sunset, ChevronRight } from "lucide-react";
import { api, fmtTime } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { getPendingForTask, newClientCompletionId } from "../lib/taskSync";
import { useEngineTasksToday, horseLabel } from "../lib/engineTasks";
import { Link, useLocation } from "react-router-dom";
import OwnerReadsHint from "../components/OwnerReadsHint";
import HeldInstructionsCheck from "../components/HeldInstructionsCheck";
import { InstructionReviewNotices } from "../components/InstructionReviewNotice";
import { HOLD_SENTENCE, urgentHeldHorses } from "../lib/instructionReviews";

// Turnout records actual work against the existing task. These controls never
// edit the standing group, destination, housing plan or optional-help setting.
const canonicalInput = value => Array.isArray(value) ? value.map(canonicalInput)
  : value && typeof value === "object" ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonicalInput(value[key])])) : value;
const samePrivateCommand = (queued, pending) => !queued.commandCopies && queued.action === pending.kind
  && Object.entries(pending.body).every(([key, value]) => JSON.stringify(canonicalInput(queued.body?.[key])) === JSON.stringify(canonicalInput(value)));
// FF-09-R004 (CARE_TURNOUT_EXCEPTIONS_ENABLED; the read says turnout_held_offered): a horse held inside for this
// occurrence, with a reason, and the manager contacted directly. A held horse is not moved; the plan stays as it is.
const HELD_REASONS = [["missing_required_gear", "Missing required gear"], ["other", "Another reason (say why below)"]];
const HELD_REASON_WORDS = { missing_required_gear: "missing required gear", other: "another reason" };
const CONTACT_METHODS = { phone: "by phone", in_person: "in person" };
const NO_CONTACT = { recorded: false, method: "", name: "", at: "", outcome: "" };
const FIELD = "block w-full border rounded-lg p-2 mt-1";
// The server refuses a contact time more than five minutes from now; the screen says so before anything is queued.
const CONTACT_FUTURE_TOLERANCE_MS = 5 * 60 * 1000;
const contactLater = contact => Boolean(contact.at)
  && new Date(contact.at).getTime() > Date.now() + CONTACT_FUTURE_TOLERANCE_MS;
const contactComplete = contact => ["method", "name", "at", "outcome"].every(key => String(contact[key] || "").trim())
  && !Number.isNaN(new Date(contact.at).getTime()) && !contactLater(contact);
function TurnoutRecord({ task, horses, exception, onComplete, onSkip, onCancel, recoveryOnly = false, held = false }) {
  const [mode, setMode] = useState(exception ? "exception" : "move");
  const isException = mode === "exception";
  const [results, setResults] = useState({});
  const [determination, setDetermination] = useState("");
  const [action, setAction] = useState("");
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const [contact, setContact] = useState(NO_CONTACT);
  const offered = Boolean(task.turnout_held_offered);
  const [busy, setBusy] = useState(false);
  const gate = useRef(false);
  const [pending, setPending] = useState(null);
  const [error, setError] = useState("");
  const [retryAllowed, setRetryAllowed] = useState(false);
  const scope = useOperationalContext(() => {
    setResults({}); setDetermination(""); setAction(""); setReason(""); setNote(""); setContact(NO_CONTACT);
    setPending(null); setError("");
  });
  // Without the offer the draft keeps main's keys, since a server without this change refuses an unknown one
  // (the lead, item 4).
  const form = { mode, results, determination, action, reason, note, ...(offered ? { contact } : {}) };
  const recovery = useProtectedDraft({ adapter: "engine_turnout", subjectId: task.id, recordId: task.turnout_source_version,
    sourceVersion: "engine-turnout:v1", enabled: Boolean(task.turnout_source_version) && !scope.locked,
    label: `Turnout record for ${horseLabel(task, horses)}`, value: { form, submission: pending },
    onRestore: saved => {
      const old = saved.form || {};
      setMode(old.mode || (exception ? "exception" : "move")); setResults(old.results || {});
      setDetermination(old.determination || ""); setAction(old.action || ""); setReason(old.reason || "");
      setNote(old.note || ""); setContact({ ...NO_CONTACT, ...(old.contact || {}) });
      setPending(saved.submission || null);
    },
    onSubmit: async () => { setError("Review this record and use its explicit save button. Private preservation does not record care."); return false; },
    onLock: scope.lock,
  });
  const finish = async current => { if (!current()) return; if (await recovery.complete() && current()) onCancel(); else if (current()) setError("The record is saved for synchronization, but private cleanup needs attention. Do not submit it again."); };
  const enqueueOriginal = async command => {
    const current = scope.capture();
    const saved = command.kind === "skip" ? await onSkip(task, command.body) : await onComplete(task, command.body);
    if (!current()) return;
    if (saved) await finish(current);
    else setError("The original record remains privately preserved. Check its saved outcome before retrying.");
  };
  const check = async () => {
    if (gate.current || !pending || scope.locked) return;
    gate.current = true; setBusy(true); setError(""); const current = scope.capture();
    try {
      const queued = getPendingForTask(task.id).find(item => item.id === pending.body.client_completion_id);
      if (queued) {
        if (!samePrivateCommand(queued, pending)) throw new Error("Separate input uses this action identity. Keep the private original for review.");
        await finish(current); return;
      }
      const { data } = await api.get(`/tasks/${task.id}/completion-receipts/${encodeURIComponent(pending.body.client_completion_id)}`, scope.requestConfig);
      if (data?.state !== "recorded" || data?.completion?.voided || data?.completion?.client_completion_id !== pending.body.client_completion_id) throw new Error("The original outcome needs review.");
      if (current()) await finish(current);
    } catch (failure) { if (current()) { setRetryAllowed(failure?.response?.status === 404); setError("No matching recorded outcome was confirmed. Keep the original saved record; it has not been submitted again."); } }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const ids = [...new Set(task.linked_horse_ids || [])];
  const substitute = ids.some(id => results[id]?.gear === "substitute");
  const heldIds = offered && !isException ? ids.filter(id => results[id]?.held) : [];
  const anyHeld = heldIds.length > 0;
  const needsExplanation = isException || substitute || anyHeld;
  const explained = [determination, action, reason].every(value => value.trim());
  const horsesConfirmed = ids.length > 0 && ids.every(id => (results[id]?.moved && results[id]?.gear)
    || (offered && results[id]?.held && results[id]?.heldReason));
  const contactReady = !anyHeld || !contact.recorded || contactComplete(contact);
  const valid = (!recoveryOnly || (recovery.restored && !["completed", "skipped", "cancelled"].includes(task.status)))
    && (isException || (horsesConfirmed && contactReady)) && (!needsExplanation || explained);
  // A horse either made this move or was held inside: choosing one clears the other, and a held horse has no gear.
  const update = (id, field, value) => setResults(previous => {
    const row = { ...previous[id], [field]: value };
    if (field === "held" && value) { row.moved = false; row.gear = ""; }
    if (field === "held" && !value) delete row.heldReason;
    if (field === "moved" && value) { delete row.held; delete row.heldReason; }
    return { ...previous, [id]: row };
  });
  const updateContact = key => event => setContact(previous => ({ ...previous,
    [key]: key === "recorded" ? event.target.checked : event.target.value }));
  const save = async event => {
    event.preventDefault();
    if (gate.current || !valid || !recovery.ready || scope.locked || pending || (held && !isException)) return;
    gate.current = true; setBusy(true);
    const explanation = needsExplanation ? `Determination: ${determination.trim()}\nAction taken: ${action.trim()}\nReason: ${reason.trim()}` : "";
    const notes = [explanation, note.trim()].filter(Boolean).join("\n");
    const body = isException ? { client_completion_id: newClientCompletionId(), refused: false, reason: reason.trim(), notes, completed_at: new Date().toISOString(), turnout_source_version: task.turnout_source_version }
      : { client_completion_id: newClientCompletionId(), completed_at: new Date().toISOString(),
          // done when every horse moved; partial when some were held inside; skipped when all were (the server checks)
          outcome: !anyHeld ? "done" : heldIds.length === ids.length ? "skipped" : "partial", notes: notes || null,
          turnout_source_version: task.turnout_source_version, payload_actual: {
            horse_results: ids.map(id => heldIds.includes(id)
              ? { horse_id: id, moved: false, held: true, held_reason: results[id].heldReason }
              : { horse_id: id, moved: true, gear_outcome: results[id].gear }),
            ...(needsExplanation ? { determination: determination.trim(), action_taken: action.trim(), reason: reason.trim() } : {}),
            ...(anyHeld && contact.recorded ? { manager_contact: { method: contact.method,
              contacted_name: contact.name.trim(), contacted_at: new Date(contact.at).toISOString(),
              outcome: contact.outcome.trim() } } : {}),
          } };
    const command = { kind: isException ? "skip" : "complete", state: "unknown", body };
    const current = scope.capture();
    try {
      await recovery.preserve({ form, submission: command });
      if (!current()) return;
      setPending(command); await enqueueOriginal(command);
    } catch (failure) { if (current()) setError(failure.message || "Private input could not be preserved. No care record was submitted."); }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const frozen = busy || Boolean(pending) || scope.locked;
  const saveLabel = isException ? "Save exception" : anyHeld ? "Save turnout record" : "Save completed move";
  const noteHorse = ids.length === 1 ? ids[0] : null;  // the staff-note link needs one horse
  const textField = (label, value, setValue) => <div className="mt-3"><label className="block text-sm">{label}<textarea className="block w-full rounded-lg border p-2 mt-1" value={value} maxLength={1500} required disabled={frozen} onChange={event => setValue(event.target.value)} /></label><OwnerReadsHint horseId={noteHorse} /></div>;
  return <form onSubmit={save} className="mt-3 border rounded-xl p-4" aria-label={isException ? "Record turnout exception" : "Record actual turnout move"}>
    <h3 className="font-medium">{isException ? "Record What Happened" : "Confirm Turnout Move"}</h3>
    {recoveryOnly && <p role="status" className="text-sm mt-2">Review your retained input for this exact occurrence. Private restoration does not record a move or change the plan.</p>}
    <p className="text-sm mt-1">This record applies to this occurrence. Standing turnout instructions stay in place.</p>
    {!isException && <>
      <p className="text-sm mt-2">{offered
        ? "Confirm every horse and its required gear, or mark a horse held inside and say why. "
          + "A horse held inside stays where it is."
        : "Confirm every horse and its required gear. "
          + "If any horse did not make this move, record an exception instead."}</p>
      {ids.length === 0 && <p role="status" className="mt-2">This task has no named horses. Open Today's Tasks and review the task before confirming a move.</p>}
      {ids.map(id => {
        const name = horses[id]?.name || id;
        const heldInside = offered && Boolean(results[id]?.held);
        return <fieldset key={id} className="mt-3 border rounded-lg p-3">
          <legend>{name}</legend>
          <label><input type="checkbox" checked={Boolean(results[id]?.moved)} disabled={frozen}
            onChange={event => update(id, "moved", event.target.checked)} /> {name} made this move</label>
          {offered && <label className="block mt-2"><input type="checkbox" checked={heldInside} disabled={frozen}
            onChange={event => update(id, "held", event.target.checked)} /> {name} was held inside</label>}
          {heldInside
            ? <label className="block mt-2">Why {name} was held inside<select className={FIELD}
              value={results[id]?.heldReason || ""} disabled={frozen}
              onChange={event => update(id, "heldReason", event.target.value)}>
              <option value="">Select a reason</option>
              {HELD_REASONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            : <label className="block mt-2">Gear outcome for {name}<select className={FIELD}
              value={results[id]?.gear || ""} disabled={frozen}
              onChange={event => update(id, "gear", event.target.value)}>
              <option value="">Select actual gear outcome</option>
              <option value="as_instructed">Required gear and care items checked as instructed</option>
              <option value="substitute">Substitute used</option>
              <option value="not_required">No gear required by the instructions</option>
            </select></label>}
        </fieldset>;
      })}
      {anyHeld && <fieldset className="mt-3 border rounded-lg p-3" data-testid={`turnout-contact-entry-${task.id}`}>
        <legend>Manager contact (optional)</legend>
        <label><input type="checkbox" checked={contact.recorded} disabled={frozen}
          onChange={updateContact("recorded")} />
          {" "}I contacted a manager directly</label>
        {contact.recorded && <>
          <label className="block mt-2">How you contacted them<select className={FIELD}
            value={contact.method} disabled={frozen} onChange={updateContact("method")}>
            <option value="">Select how</option>
            {Object.entries(CONTACT_METHODS).map(([value, words]) =>
              <option key={value} value={value}>{words[0].toUpperCase() + words.slice(1)}</option>)}
          </select></label>
          <label className="block mt-2">Who you contacted<input type="text" className={FIELD}
            maxLength={120} value={contact.name} disabled={frozen} onChange={updateContact("name")} /></label>
          <label className="block mt-2">When you contacted them<input type="datetime-local" className={FIELD}
            value={contact.at} disabled={frozen} onChange={updateContact("at")} /></label>
          {contactLater(contact)
            && <p role="status" className="text-sm mt-1">The contact time can't be later than now.</p>}
          <label className="block mt-2">What they said<textarea className={FIELD} maxLength={1000}
            value={contact.outcome} disabled={frozen} onChange={updateContact("outcome")} /></label>
        </>}
      </fieldset>}
    </>}
    {needsExplanation && <>{textField("Determination", determination, setDetermination)}{textField("Action taken", action, setAction)}{textField("Reason", reason, setReason)}</>}
    <div className="mt-3"><label className="block text-sm">Additional notes (optional)<textarea className="block w-full rounded-lg border p-2 mt-1" maxLength={1500} value={note} disabled={frozen} onChange={event => setNote(event.target.value)} /></label><OwnerReadsHint horseId={noteHorse} /></div>
    <div className="flex flex-wrap gap-2 mt-3">
      {held && !isException && <p role="status" className="w-full text-sm text-equine-clay"
        data-testid={`turnout-held-${task.id}`}>
        {HOLD_SENTENCE} An exception can still be saved.</p>}
      <button type="submit" className="btn-primary min-h-[44px]"
        disabled={!valid || frozen || !recovery.ready || (held && !isException)}>
        {busy ? "Saving on this device…" : saveLabel}</button>
      <button type="button" className="btn-secondary min-h-[44px]" disabled={busy || scope.locked}
        onClick={() => recovery.guardLocalLeave(onCancel)}>Close</button>
    </div>
    {pending && <div className="mt-3"><p>The original action is preserved. Check its outcome before making another record.</p><button type="button" className="btn-secondary" disabled={busy || scope.locked} onClick={check}>Check saved action</button>{retryAllowed && <button type="button" className="btn-secondary ml-2" disabled={busy || scope.locked} onClick={async () => { if (gate.current) return; gate.current = true; setBusy(true); try { await enqueueOriginal(pending); } finally { gate.current = false; setBusy(false); } }}>Retry same saved record</button>}</div>}
    {error && <p role="alert" className="mt-2">{error}</p>}
    <RecoveryStatus recovery={recovery} />
    <p className="text-sm mt-2">Saving on this device is separate from server confirmation.</p>
  </form>;
}

const completedMove = task => task.status === "completed" && task.execution?.outcome === "done";
const gearConfirmed = task => {
  const ids = [...new Set(task.linked_horse_ids || [])];
  const results = task.execution?.payload_actual?.horse_results;
  return ids.length > 0 && Array.isArray(results) && results.length === ids.length && ids.every(id => results.filter(result => result?.horse_id === id && result.moved === true && ["as_instructed", "substitute", "not_required"].includes(result.gear_outcome)).length === 1);
};
const exceptionRecorded = task => ["partial", "issue", "refused", "skipped"].includes(task.execution?.outcome);
const syncLabel = state => state === "failed" ? "Not saved to server" : state === "held" ? "Needs review" : "Awaiting server confirmation";
const TurnoutRow = ({ task, horses, onComplete, onSkip, onCheck, syncState, readBlocked, reviews }) => {
  const [record, setRecord] = useState(null);
  const completed = completedMove(task);
  const skipped = exceptionRecorded(task);
  const payload = task.payload || {};
  const detail = [payload.paddock, payload.group, payload.weather_note].filter(value => typeof value === "string" && value).join(" · ");
  const gear = Array.isArray(payload.gear) ? payload.gear.filter(item => typeof item === "string").join(", ") : typeof payload.gear === "string" ? payload.gear : "";
  const isOut = task.category === "turnout_out";
  // FF-08-R005 / C65: an unreviewed urgent change holds the recorded move (an exception is a skip and still records).
  const held = urgentHeldHorses(task, reviews).length > 0;
  // FF-09-R004: the horses this record held inside, and the manager contacted, as the server kept them.
  const recorded = task.execution?.payload_actual?.horse_results;
  const heldInside = Array.isArray(recorded) ? recorded.filter(result => result?.held === true) : [];
  const contact = task.execution?.turnout_contact || null;
  return <div data-testid={`turnout-row-${task.id}`} className="py-3 hairline">
    <div className="flex items-start gap-3">
      {isOut ? <Sunrise className="w-4 h-4 flex-shrink-0 mt-1" /> : <Sunset className="w-4 h-4 flex-shrink-0 mt-1" />}
      <div className="flex-1 min-w-0">
        <div className="text-sm">{horseLabel(task, horses)} · {fmtTime(task.scheduled_at)}</div>
        <div className="text-sm">{task.title}{detail && ` — ${detail}`}</div>
        {!completed && !skipped && !["completed", "skipped", "cancelled"].includes(task.status) && <InstructionReviewNotices task={task} horses={horses} reviews={reviews} />}
        {gear && <p className="text-sm mt-1">Planned gear: {gear}</p>}
        {typeof payload.bring_in_instruction === "string" && <p className="text-sm">Bring-in instruction: {payload.bring_in_instruction}</p>}
        {/* FF-09-R005 (CARE_WEATHER_CONTEXT_ENABLED; the read sends turnout_written_instructions): each horse's own
            written instructions from its Care Ledger, as written. Context only: the app decides nothing from them. */}
        {(Array.isArray(task.turnout_written_instructions) ? task.turnout_written_instructions : []).map(item =>
          <div key={item.horse_id} className="text-sm mt-1" data-testid={`turnout-written-${task.id}-${item.horse_id}`}>
            <p>{horses[item.horse_id]?.name ? `${horses[item.horse_id].name}'s care plan` : "This horse's care plan"}</p>
            {typeof item.weather_rules === "string" && <p className="whitespace-pre-wrap">Weather rules: {item.weather_rules}</p>}
            {typeof item.required_apparel === "string" && <p>Required apparel: {item.required_apparel}</p>}
          </div>)}
        {task.execution?.notes && <p className="text-sm whitespace-pre-wrap">{task.execution.notes}</p>}
        {task.notes && <p className="text-sm whitespace-pre-wrap">{task.notes}</p>}
        {heldInside.map(result => <p key={result.horse_id} className="text-sm mt-1">
          {horses[result.horse_id]?.name || result.horse_id} held inside:{" "}
          {HELD_REASON_WORDS[result.held_reason] || "reason not recorded"}</p>)}
        {contact && <p data-testid={`turnout-contact-${task.id}`} className="text-sm">
          Manager contacted {CONTACT_METHODS[contact.method] || "directly"}:{" "}
          {contact.contacted_name || "name not recorded"}, {fmtTime(contact.contacted_at)}.
          They said: {contact.outcome}</p>}
        {syncState ? <p data-testid={`turnout-sync-${task.id}`} role="status" className="text-sm mt-2">{syncLabel(syncState)}. <Link to="/today" className="underline">Review pending changes in Today's Tasks</Link>.{["held", "failed"].includes(syncState) && <button type="button" className="btn-secondary block mt-2" onClick={() => onCheck(task.id)}>Check saved turnout outcome</button>}</p>
          : skipped ? <p className="text-sm mt-2 text-equine-clay">{task.execution?.outcome === "partial" ? "Partially completed — exception recorded" : task.execution?.outcome === "issue" ? "Issue recorded — completion needs review" : "Not completed — exception recorded"}</p>
          : completed ? gearConfirmed(task) ? <p className="text-sm mt-2 inline-flex gap-1 items-center"><CheckCircle2 aria-hidden="true" className="w-4 h-4 text-equine-sage" /> Move and gear confirmation recorded</p> : <p className="text-sm mt-2">Move recorded — gear details unavailable</p>
          : ["completed", "skipped"].includes(task.status) ? <p className="text-sm mt-2">Recorded task needs review — actual move outcome unavailable</p>
          : task.status === "cancelled" ? <p className="text-sm mt-2">Cancelled — no move recorded</p>
          : !record && <div className="flex flex-wrap gap-2 mt-2">
            <button type="button" data-testid={`turnout-complete-${task.id}`} disabled={readBlocked || held} onClick={() => setRecord("move")} className="btn-primary min-h-[44px]">{isOut ? "Record out" : "Record in"}</button>
            <button type="button" data-testid={`turnout-skip-${task.id}`} disabled={readBlocked} onClick={() => setRecord("exception")} className="btn-secondary min-h-[44px]">Not completed / exception</button>
          </div>}
      </div>
    </div>
    {record && !readBlocked && <TurnoutRecord task={task} horses={horses} exception={record === "exception"} onComplete={onComplete} onSkip={onSkip} onCancel={() => setRecord(null)} held={held} />}
  </div>;
};

function TurnoutRecoveryEntry({ taskId, sourceVersion, horses, onComplete, onSkip, reviews }) {
  const [task, setTask] = useState(null), [message, setMessage] = useState('Checking the retained turnout occurrence…');
  const scope = useOperationalContext(() => { setTask(null); setMessage('Sign in again to review this retained turnout input.'); });
  const { capture, requestConfig, locked } = scope;
  useEffect(() => {
    const current = capture(); setTask(null);
    if (!taskId || !/^[a-f0-9]{64}$/.test(sourceVersion || '')) { setMessage('This recovery link is incomplete. Open your private drafts and choose the original turnout record.'); return; }
    api.get(`/tasks?task_id=${encodeURIComponent(taskId)}`, requestConfig).then(({ data }) => {
      if (!current()) return;
      const exact = (data.items || []).find(row => row.id === taskId && ['turnout_out', 'turnout_in'].includes(row.category));
      if (!exact || exact.turnout_source_version !== sourceVersion) { setMessage('The original turnout occurrence or instructions changed, or access is unavailable. Your input stays retained; review it through Private drafts.'); return; }
      setTask(exact); setMessage('');
    }).catch(() => { if (current()) setMessage('The original turnout occurrence could not be checked. Your retained input has not been removed.'); });
    // Exact task/source/context changes remount this entry; late reads are fenced.
  }, [taskId, sourceVersion, capture, requestConfig]);
  return <Card className="mb-4" data-testid="turnout-recovery-entry"><h2>Retained Turnout Record</h2>
    <div className="flex gap-3"><Link className="underline" to="/account/private-drafts">Back to Private drafts</Link><Link className="underline" to="/turnout">Today’s turnout</Link></div>
    {message && <p role="status" className="mt-2">{message}</p>}
    {task && !locked && <><p className="text-sm mt-2">{task.title} · {new Date(task.scheduled_at).toLocaleString()}</p>
      <TurnoutRecord key={`${task.id}:${sourceVersion}`} task={task} horses={horses} exception={false} recoveryOnly onComplete={onComplete} onSkip={onSkip} onCancel={() => { setTask(null); setMessage('Retained record closed. Your ordinary turnout plan is below.'); }} held={urgentHeldHorses(task, reviews).length > 0} /></>}
  </Card>;
}

export default function Turnout() {
  const location = useLocation();
  const recoveryLink = new URLSearchParams(location.search);
  const recoveryTask = recoveryLink.get("recoverTask"), recoverySource = recoveryLink.get("recoverSource");
  const { tasks, horses, loading, complete, skip, syncStateForTask, error, readError, locked, reload, checkTurnout, instructionReviews, instructionReviewCheck } = useEngineTasksToday(["turnout_out", "turnout_in"], { confirmedOnly: true });
  if (locked) return <p>Turnout is locked. Reopen after signing in or changing workspace.</p>;
  const completed = tasks.filter(task => completedMove(task) && !syncStateForTask(task.id)).length;
  const exceptions = tasks.filter(task => exceptionRecorded(task) && !syncStateForTask(task.id)).length;
  const cancelled = tasks.filter(task => task.status === "cancelled" && !syncStateForTask(task.id)).length;
  const remaining = tasks.length - completed - exceptions - cancelled;
  const groups = [{ key: "out", label: "Turnout out", items: tasks.filter(task => task.category === "turnout_out"), icon: Sunrise }, { key: "in", label: "Bring in", items: tasks.filter(task => task.category === "turnout_in"), icon: Sunset }];
  return <div data-testid="turnout-page" className="pb-20 lg:pb-8">
    <PageHeader eyebrow="Turnout & Pastures" title="Today's Turnout" subtitle="Follow the assigned turnout plan, then record each actual move or exception." action={<Link to="/today" data-testid="turnout-open-today" className="inline-flex items-center gap-1 text-sm">Open Today's Tasks <ChevronRight className="w-4 h-4" /></Link>} />
    <HeldInstructionsCheck reviews={instructionReviewCheck} />
    {recoveryTask && <TurnoutRecoveryEntry key={`${recoveryTask}:${recoverySource}`} taskId={recoveryTask} sourceVersion={recoverySource} horses={horses} onComplete={complete} onSkip={skip} reviews={instructionReviews} />}
    <Card className="mb-6 flex items-center justify-between flex-wrap gap-3" data-testid="turnout-summary">
      <div className="flex items-center gap-3"><Trees aria-hidden="true" className="w-5 h-5" /><div><div className="text-sm">{completed} of {tasks.length} moves confirmed</div><p className="text-sm">{exceptions} {exceptions === 1 ? "exception" : "exceptions"} · {remaining} remaining{cancelled > 0 && ` · ${cancelled} cancelled`}</p></div></div>
      {!loading && !error && tasks.length > 0 && completed === tasks.length && (tasks.every(gearConfirmed) ? <StatusPill tone="success" dot>All scheduled moves confirmed</StatusPill> : <StatusPill tone="warning">Moves recorded; review gear evidence</StatusPill>)}
    </Card>
    {error && <div role="alert" className="border rounded-xl p-4 my-4"><p>{error}</p>{readError && <button className="btn-secondary mt-2" type="button" onClick={reload}>Try again</button>}</div>}
    {loading && tasks.length === 0 ? <Card><p role="status" className="py-6 text-center">Loading turnout plan…</p></Card>
      : tasks.length === 0 ? !error && <Card><p className="py-8 text-center">No turnout moves scheduled for today.</p></Card>
      : groups.map(group => group.items.length > 0 && <Card key={group.key} className="mb-4" data-testid={`turnout-group-${group.key}`}><div className="flex items-center gap-2 mb-3"><group.icon aria-hidden="true" className="w-4 h-4" /><h2>{group.label} · {group.items.length}</h2></div>{group.items.map(task => <TurnoutRow key={task.id} task={task} horses={horses} onComplete={complete} onSkip={skip} onCheck={checkTurnout} syncState={syncStateForTask(task.id)} readBlocked={readError || (task.id === recoveryTask && task.turnout_source_version === recoverySource)} reviews={instructionReviews} />)}</Card>)}
  </div>;
}
