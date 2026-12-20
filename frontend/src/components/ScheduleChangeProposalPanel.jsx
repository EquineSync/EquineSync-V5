import React, { useRef, useState } from 'react';
import { useAuth } from '../context/AuthContext';
import { activeBarn, api } from '../lib/api';
import { useOperationalContext } from '../hooks/useOperationalRecovery';
import useProtectedDraft from '../hooks/useProtectedDraft';
import { RecoveryStatus } from '../context/InputRecoveryContext';

const ROOT = '/lesson-change-proposals';
const empty = () => ({ form: { job_id: '', lesson_id: '', candidate_index: '', proposed_date: '', proposed_time: '', duration_min: '', arena_name: '', reason: '' }, pendingConfirmation: null });
const selection = form => ({ ...form, candidate_index: Number(form.candidate_index), duration_min: Number(form.duration_min), arena_name: form.arena_name.trim(), reason: form.reason.trim() });
const equal = (a, b) => JSON.stringify(Object.entries(a || {}).sort()) === JSON.stringify(Object.entries(b || {}).sort());
const newId = () => globalThis.crypto?.randomUUID?.() || `schedule-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const BLOCKERS = { current_review_required: 'The source changed; a fresh review is required.', scheduling_agreement_required: 'Scheduling approval is still required.', guardian_agreement_required: 'Current guardian readiness or agreement requires review.', arena_agreement_required: 'The proposed arena time conflicts and requires arena agreement.', participant_conflict_review_required: 'The trainer, horse or rider already has a recorded lesson or session at this time.', participant_availability_unknown: 'A participant or a recorded schedule could not be checked, so availability is unknown, not clear.', proposed_time_passed: 'The proposed time has already passed. Make a new proposal.', lease_lessons_not_granted: "This horse's lease does not include lessons.", rider_not_allowed_by_lease: "This horse's lease does not allow this rider in lessons." };
const PARTICIPANT = { no_recorded_conflict: 'no recorded conflict', recorded_conflict: 'recorded conflict', unknown: 'unknown', not_applicable: 'not applicable' };

export default function ScheduleChangeProposalPanel({ lessons = [], onLessonsChanged }) {
  const { user } = useAuth() || {};
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  if (!user?.id || !barn || !['admin', 'barn_manager', 'trainer'].includes(user.role)) return null;
  return <Workspace key={JSON.stringify([user.id, barn, user.role])} barn={barn} lessons={lessons} user={user} onLessonsChanged={onLessonsChanged} />;
}

function Workspace({ barn, lessons, user, onLessonsChanged }) {
  const [open, setOpen] = useState(false);
  const [raw, setRaw] = useState(empty); const value = useRef(raw); value.current = raw;
  const [jobs, setJobs] = useState([]), [history, setHistory] = useState([]);
  const [view, setView] = useState(null), [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const gate = useRef(false);
  const put = next => { value.current = next; setRaw(next); };
  const scope = useOperationalContext(() => { setView(null); setConfirmed(false); setJobs([]); setHistory([]); put(empty()); });
  const recovery = useProtectedDraft({ adapter: 'schedule_change_review', subjectId: barn, recordId: 'new', sourceVersion: 'schedule-change:v1',
    enabled: open && !scope.locked, value: raw, label: 'Private schedule-change review', onSubmit: async () => false,
    onRestore: saved => { put({ ...empty(), ...saved }); setView(null); setConfirmed(false); setMessage('Private input restored. Reload current source and agreement checks; confirmation is not restored.'); },
    onLock: scope.lock, onDiscard: () => { if (value.current.pendingConfirmation) throw new Error('Reconcile the original request first.'); put(empty()); setView(null); setConfirmed(false); },
  });
  const run = async fn => {
    if (gate.current || scope.locked) return;
    gate.current = true; setBusy(true); const current = scope.capture();
    try { await fn(current); }
    catch (error) { if (current()) {
      if ([401, 403].includes(error?.response?.status)) scope.lock();
      setConfirmed(false);
      setMessage(value.current.pendingConfirmation ? 'The original result is unresolved. Keep this request and check its receipt; do not submit a replacement.' : 'Current review is unavailable. Reload sources and agreement checks before confirming.');
    } } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const load = () => run(async current => {
    const sources = await api.get(`${ROOT}/sources`, scope.requestConfig); if (!current()) return;
    const recent = await api.get(ROOT, scope.requestConfig); if (!current()) return;
    setJobs(sources.data.jobs || []); setHistory(recent.data.proposals || []); setView(null); setConfirmed(false);
    setMessage('Current private schedule extractions and retained proposals loaded.');
  });
  const change = (key, val) => { put({ ...value.current, form: { ...value.current.form, [key]: val } }); setView(null); setConfirmed(false); };
  const checkContext = () => run(async current => {
    if (value.current.pendingConfirmation || !recovery.ready) return;
    const body = selection(value.current.form);
    const { data } = await api.post(`${ROOT}/context`, body, scope.requestConfig);
    if (!current()) return;
    if (!equal(body, data.selection) || data.effect !== 'pending_scheduling_agreement_only') throw new Error('Context mismatch');
    setView(data); setConfirmed(false); setMessage('Review the original candidate, your proposed change and current agreement requirements.');
  });
  const accept = async (data, body, current) => {
    if (data?.request_id !== body.request_id || data?.lesson_id !== body.lesson_id || !['held_for_agreement', 'rejected'].includes(data?.state) || data?.calendar_changed !== false || data?.messages_sent !== false || data?.reviewed_context?.context_version !== body.context_version || data?.reviewed_context?.output_version !== body.expected_output_version || !equal(data?.reviewed_context?.selection, selection(value.current.form))) throw new Error('Receipt mismatch');
    const next = { ...value.current, pendingConfirmation: null }; await recovery.preserve(next); if (!current()) return;
    put(next); setConfirmed(false); setView(null); setHistory(old => [data, ...old.filter(row => row.id !== data.id)]);
    setMessage(data.state === 'rejected' ? 'The original proposal was rejected before any schedule change. Reload and review the current source before submitting another proposal.' : 'Reviewed proposal retained for scheduling agreement. The calendar is unchanged and no message was sent.');
  };
  const confirm = () => run(async current => {
    if (!confirmed || !view || !recovery.ready || value.current.pendingConfirmation || !equal(view.selection, selection(value.current.form))) return;
    const body = { ...view.selection, request_id: newId(), expected_output_version: view.output_version, context_version: view.context_version, confirm_review: true };
    const next = { ...value.current, pendingConfirmation: { body } }; await recovery.preserve(next); if (!current()) return;
    put(next); setConfirmed(false);
    const { data } = await api.post(`${ROOT}/confirm`, body, scope.requestConfig); if (current()) await accept(data, body, current);
  });
  const receipt = () => run(async current => {
    const body = value.current.pendingConfirmation?.body; if (!body || !recovery.ready) return;
    const { data } = await api.get(`${ROOT}/receipts/${encodeURIComponent(body.request_id)}`, scope.requestConfig); if (current()) await accept(data, body, current);
  });
  if (scope.locked) return <p role="status">Schedule review is locked. Reopen Lessons to check your current access.</p>;
  const disabled = busy || !recovery.ready || Boolean(raw.pendingConfirmation);
  const job = jobs.find(row => row.id === raw.form.job_id);
  return <section className="mb-6 border rounded p-4" aria-label="Reviewed schedule change">
    <h2 className="font-semibold">Review a proposed schedule change</h2>
    <p>Bring a retained lesson-schedule extraction from AI Assistant into the scheduling workflow. Confirmation records a proposal for agreement; it does not move a lesson or contact anyone.</p>
    {!open ? <button type="button" onClick={() => setOpen(true)}>Open schedule proposal review</button> : <>
      <RecoveryStatus recovery={recovery} /><p role="status">{message}</p>
      <button type="button" disabled={busy} onClick={load}>Load sources and retained proposals</button>
      <fieldset disabled={disabled}>
        <label className="block">Schedule extraction<select value={raw.form.job_id} onChange={e => { change('job_id', e.target.value); change('candidate_index', ''); }}><option value="">Choose your retained extraction</option>{jobs.map((row, index) => <option key={row.id} value={row.id}>Schedule extraction {index + 1}</option>)}</select></label>
        <label className="block">Source candidate<select value={raw.form.candidate_index} onChange={e => change('candidate_index', e.target.value)}><option value="">Choose a candidate</option>{(job?.candidates || []).map((row, index) => <option key={index} value={index}>Candidate {index + 1}</option>)}</select></label>
        {job && raw.form.candidate_index !== '' && <div><h3>Unverified source candidate</h3><pre className="whitespace-pre-wrap">{JSON.stringify(job.candidates[Number(raw.form.candidate_index)], null, 2)}</pre></div>}
        <label className="block">Current lesson<select value={raw.form.lesson_id} onChange={e => change('lesson_id', e.target.value)}><option value="">Choose an authorized lesson</option>{lessons.map(row => <option key={row.id} value={row.id}>{row.start_time} — {row.focus || row.id}</option>)}</select></label>
        <label className="block">Proposed local date<input type="date" value={raw.form.proposed_date} onChange={e => change('proposed_date', e.target.value)} /></label>
        <label className="block">Proposed arena local time<input type="time" value={raw.form.proposed_time} onChange={e => change('proposed_time', e.target.value)} /></label>
        <label className="block">Duration in minutes<input type="number" min="1" max="480" value={raw.form.duration_min} onChange={e => change('duration_min', e.target.value)} /></label>
        <label className="block">Arena name<input maxLength={100} value={raw.form.arena_name} onChange={e => change('arena_name', e.target.value)} /></label>
        <label className="block">Reviewed reason<textarea maxLength={2000} value={raw.form.reason} onChange={e => change('reason', e.target.value)} /></label>
      </fieldset>
      <button type="button" disabled={disabled || Object.values(raw.form).some(v => !String(v).trim())} onClick={checkContext}>Check current source and agreements</button>
      {view && <div><h3>Current agreement requirements</h3><p>Original lesson: {view.lesson.start_time}. Proposed: {view.selection.proposed_date} {view.selection.proposed_time}, {view.selection.duration_min} minutes in {view.selection.arena_name}.</p>
        {view.blockers.map(code => <p key={code}>{BLOCKERS[code] || 'Current scheduling review is required.'}</p>)}
        {view.participants && <p>Recorded schedules — {['trainer', 'horse', 'rider'].map(s => `${s}: ${PARTICIPANT[view.participants.subjects?.[s]?.state] || 'unknown'}`).join('; ')}. Personal availability is not recorded in EquineSync.</p>}
        <p>Communication is separately unapproved. Review guardian involvement, recipients and content in the ordinary communication workflow. No mail or SMS is sent here.</p>
        <label><input type="checkbox" checked={confirmed} disabled={disabled} onChange={e => setConfirmed(e.target.checked)} />I reviewed this exact source and proposed change. Submit it for scheduling agreement only.</label>
        <button type="button" disabled={disabled || !confirmed} onClick={confirm}>Confirm reviewed proposal for agreement</button>
      </div>}
      {raw.pendingConfirmation && <button type="button" disabled={busy || !recovery.ready} onClick={receipt}>Check original proposal receipt</button>}
      {history.length > 0 && <div><h3>Retained scheduling proposals</h3>{history.map(row => <article key={row.id} className="border rounded p-3 my-2"><p>{row.state === 'rejected' ? 'Rejected; fresh review required' : row.state === 'applied' ? 'Applied' : 'Held for agreement'} — {row.reviewed_context.selection.proposed_date} {row.reviewed_context.selection.proposed_time} in {row.reviewed_context.selection.arena_name}.</p>
        {row.state !== 'applied' && <>{row.source_current === false && <p>The source or agreement state changed. This historical proposal is not current approval.</p>}
        {(row.current_context || row.reviewed_context).blockers.map(code => <p key={code}>{BLOCKERS[code] || 'Scheduling review required.'}</p>)}
        <p>Next: resolve required guardian and arena agreement with their authorized owners. Then use the ordinary lesson Reschedule action only after its current requirements are satisfied. Communication recipients and content require a separate review. This retained proposal grants no scheduling or sending authority.</p></>}
        {user.role === 'trainer' && row.state === 'held_for_agreement' && <ApplyControls row={row} run={run} scope={scope} busy={busy} setMessage={setMessage}
          onApplied={data => { setHistory(old => old.map(item => item.id === row.id ? { ...item, ...data.proposal, current_context: null } : item)); onLessonsChanged?.(); }}
          onUse={choice => { put({ ...value.current, form: Object.fromEntries(Object.entries(choice).map(([k, v]) => [k, String(v)])) }); setView(null); setConfirmed(false); setMessage('Other time placed in the form. Check current source and agreements, then confirm it as a new proposal.'); }} />}
        {row.state === 'applied' && <p>Applied by the lesson's trainer. The arena booking was not moved and no message was sent.</p>}
      </article>)}</div>}
    </>}
  </section>;
}

// FF-38-R007 (T4): the lesson's own trainer applies a held proposal after a full recheck, or picks another clear time.
// The server answers 404 while AI_FEATURES=assistant_lesson_schedule is off, and these controls then say so and stop.
function ApplyControls({ row, run, scope, busy, setMessage, onApplied, onUse }) {
  const [check, setCheck] = useState(null), [agreed, setAgreed] = useState(false), [options, setOptions] = useState(null);
  const [off, setOff] = useState(false), [refused, setRefused] = useState(null);
  const path = `${ROOT}/${encodeURIComponent(row.id)}`;
  // 404: switched off, or this lesson is not one you teach now (covered, or taken by a substitute).
  const absent = error => { if (error?.response?.status !== 404) throw error; setOff(true); setCheck(null); setOptions(null); };
  const review = () => run(async current => {
    try { const { data } = await api.get(`${path}/apply`, scope.requestConfig); if (!current()) return;
      if (data.proposal_id !== row.id || data.arena_booking_moved !== false) throw new Error('Apply view mismatch');
      if (data.state === 'applied') { setCheck(null); onApplied({ proposal: { state: 'applied', applied_start_time: data.applied_start_time } }); setMessage('This proposal was already applied. The lesson list is refreshed.'); return; }
      setCheck(data); setAgreed(false); setRefused(null); setMessage('Current checks loaded for applying this proposal.');
    } catch (error) { absent(error); }
  });
  const apply = () => run(async current => {
    if (!check?.can_apply || !agreed) return;
    try {
      const { data } = await api.post(`${path}/apply`, { context_version: check.context_version, confirm_apply: true }, scope.requestConfig);
      if (!current()) return;
      if (data?.proposal?.state !== 'applied' || data.arena_booking_moved !== false || (data.messages_sent ?? false) !== false) throw new Error('Apply result mismatch');
      setCheck(null); setAgreed(false); onApplied(data);
      setMessage(`Lesson moved to ${data.lesson?.start_time || 'the reviewed time'}. The arena booking was not moved and no message was sent.`);
    } catch (error) {
      if (error?.response?.status === 409) {
        setAgreed(false); setCheck(null);
        const detail = error.response.data?.detail;
        // Only a conflict refusal is known to leave the lesson unchanged; anything else is checked again.
        if (detail?.code === 'schedule_conflict_review_required') { setRefused(detail.blockers || ['current_review_required']); setMessage('Not applied. The lesson is unchanged.'); }
        else { setRefused(null); setMessage('This proposal changed. Check it again before applying.'); }
        return;
      }
      absent(error);
    }
  });
  const others = () => run(async current => {
    try { const { data } = await api.get(`${path}/options`, scope.requestConfig); if (!current()) return;
      if (data.proposal_id !== row.id || data.calendar_changed !== false || data.communications?.send_allowed !== false) throw new Error('Options mismatch');
      setOptions(data); setMessage(data.options.length ? 'Other clear times from your openings are listed. Nothing was moved or sent.' : 'No other clear time was found in your openings for the next two weeks.');
    } catch (error) { absent(error); }
  });
  if (off) return <p>Applying from here is not available for this proposal. Use the ordinary lesson Reschedule action.</p>;
  return <div aria-label="Apply this proposal">
    <button type="button" disabled={busy} onClick={review}>Check before applying</button>
    <button type="button" disabled={busy} onClick={others}>Find other clear times</button>
    {refused && refused.map(code => <p key={code}>{BLOCKERS[code] || 'Current scheduling review is required.'}</p>)}
    {check && <div>
      {check.blockers.map(code => <p key={code}>{BLOCKERS[code] || 'Current scheduling review is required.'}</p>)}
      {check.can_apply ? <>
        <p>Applying moves this lesson to {check.selection.proposed_date} {check.selection.proposed_time} for {check.selection.duration_min} minutes. The arena booking is not moved and nobody is contacted. There is no override: any new conflict stops it.</p>
        <label><input type="checkbox" checked={agreed} disabled={busy} onChange={e => setAgreed(e.target.checked)} />I teach this lesson and apply this exact change.</label>
        <button type="button" disabled={busy || !agreed} onClick={apply}>Apply change</button>
      </> : <p>This proposal cannot be applied while the items above stand.</p>}
    </div>}
    {options && <div><h4>Other clear times</h4>
      {options.options.map(option => <p key={`${option.opening_id}-${option.selection.proposed_date}`}>{option.start_time}
        <button type="button" disabled={busy} onClick={() => onUse(option.selection)}>Use this time</button></p>)}
      {options.message_suggestion && <label className="block">Suggested message (edit and send it from Messages; nothing is sent here)<textarea readOnly value={options.message_suggestion} /></label>}
    </div>}
  </div>;
}
