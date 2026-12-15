// FF-41-R005: specialist reports on one incident (core/specialist_incidents.py, routes/specialist_incidents.py).
// The routes are mounted only where CARE_SPECIALIST_INCIDENTS_ENABLED is on; anywhere else the list answers 404 and
// this panel shows nothing. A report records facts only: it never infers a diagnosis, a clearance or transport
// readiness; only an entered instruction starts or ends a restriction; a planned move stays a plan; a handoff is sent
// or acknowledged only with its evidence.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, fmtDate, fmtTime } from "../lib/api";
import { isMergedHorse, withMergedHorses } from "../lib/ownerNeeded";
import { useAuth } from "../context/AuthContext";
import { can } from "../lib/permissions";

const KINDS = { disease_biosecurity: "Disease or biosecurity", quarantine: "Quarantine", fire: "Fire", weather: "Weather",
  evacuation: "Evacuation" };
const INSTRUCTION_KINDS = { restriction_start: "Start a restriction", restriction_end: "End a restriction",
  movement: "Movement", other: "Other" };
const HANDOFF = { draft: "Draft, not sent", sent: "Sent, not yet acknowledged", acknowledged: "Acknowledged by the authority" };
const HANDOFF_ORDER = ["draft", "sent", "acknowledged"];

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[13.5px]";
const label = "grid gap-1 text-[12.5px] text-equine-inkMuted";
const when = (iso) => (iso ? `${fmtDate(iso)} ${fmtTime(iso)}`.trim() : "");
const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return fallback;   // a field the server refused: the form says what it needs
  return detail?.message || fallback;
};
const newOperation = () => `sir-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
// A local date-time field's value for an instant, worked out on the instant itself: moving the local clock's minutes
// instead would land an hour out on the morning the clocks change.
const localInput = (ms) => (Number.isFinite(ms)
  ? new Date(ms - new Date(ms).getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "");
// A time a form opens with (its "now" default, to the minute, or a time already recorded) and the instant it stands for.
// While the field still shows it, that instant is sent: read back from the field it would lose any seconds, and a form
// opened in the hour the clocks go back, or kept open across a time zone change, would move it.
const nowDefault = () => {
  const ms = Math.floor(Date.now() / 60000) * 60000;
  return { shown: localInput(ms), at: new Date(ms).toISOString() };
};
const fromField = (form, key) => (form.opened?.[key] && form[key] === form.opened[key].shown
  ? form.opened[key].at : instant(form[key]));
const valid = (local) => Boolean(local) && Number.isFinite(new Date(local).getTime());
const instant = (local) => (valid(local) ? new Date(local).toISOString() : null);
const lines = (text) => text.split("\n").map((l) => l.trim()).filter(Boolean);
// Only a horse the reader can name is ever offered as a choice: two identical "a horse" choices could pick the wrong one.
const named = (ids, names) => ids.filter((id) => names[id]);
const UNNAMED = "a horse not in your list";
const NAME_NOT_LOADED = "a horse (name not loaded)";
const STALE = "This report changed meanwhile, so it is being read again. Check the latest entries, then save again.";
// A new report's operation id per person and incident, kept while this page is open: the incident view unmounts this
// panel while it reloads (after a lock, for example), and a retry after a lost answer must still send the same id.
const heldOperations = new Map();
export const forgetHeldOperations = () => heldOperations.clear();   // for tests: each starts with none held

// One attempt is one operation id with the report version it was checked against. The server's replay check covers
// both, so a retry after a lost answer sends the same pair and a saved entry comes back as itself. Any edit, or a
// refusal (4xx: nothing was written), starts a new attempt.
function useEntry({ report, path, initial, onSaved, onStale }) {
  const fresh = () => (typeof initial === "function" ? initial() : initial);
  const [form, setFormState] = useState(fresh);
  const [attempt, setAttempt] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (k) => (e) => {
    const value = e?.target ? (e.target.type === "checkbox" ? e.target.checked : e.target.value) : e;
    setFormState((f) => ({ ...f, [k]: value }));
    setAttempt(null);
  };
  const send = async (body) => {
    const a = attempt || { operation: newOperation(), version: report.version };
    setAttempt(a); setBusy(true); setError(null);
    try {
      const r = await api.post(`/specialist-incidents/${report.id}/${path}`,
        { ...body, operation_id: a.operation, expected_version: a.version });
      setAttempt(null); setFormState(fresh());
      onSaved(r.data.report);
    } catch (err) {
      const status = err?.response?.status;
      if (status >= 400 && status < 500) setAttempt(null);
      if (status === 409) {   // the report moved on: a stale version, or a rule checked against what now stands
        setError(err?.response?.data?.detail?.code === "specialist_incident_stale" ? STALE
          : errorText(err, "That conflicts with the report as it now stands, so it is being read again. Check the latest entries."));
        onStale();
      } else {
        setError(errorText(err, "That did not go through. Try again."));
      }
    } finally {
      setBusy(false);
    }
  };
  // Back to the form's starting values for the report as it now stands (after a reload changed it), saying why. Like
  // an edit, this starts a new attempt.
  const restart = (note) => { setFormState(fresh()); setAttempt(null); setError(note); };
  return { form, set, send, busy, error, restart };
}

function Shell({ title, onSubmit, busy, ready, error, onCancel, children, testid, hint }) {
  return (
    <form className="mt-3 grid gap-2 rounded-lg border border-equine-hairline p-3" aria-label={title} data-testid={testid}
      onSubmit={(e) => { e.preventDefault(); onSubmit(); }}>
      <div className="text-[13px] text-equine-ivory">{title}</div>
      {children}
      {hint && !ready ? <p className="text-[12px] text-equine-inkMuted" data-testid={`${testid}-hint`}>{hint}</p> : null}
      {error ? <p role="alert" className="text-[12.5px] text-equine-inkMuted">{error}</p> : null}
      <div className="flex gap-2">
        <button type="submit" disabled={busy || !ready} className="btn-primary text-[12px] !py-2 disabled:opacity-40">Save</button>
        <button type="button" onClick={onCancel} className="btn-secondary text-[12px] !py-2">Cancel</button>
      </div>
    </form>
  );
}

function HorsePicks({ ids, names, value, onChange, testid }) {
  return (
    <fieldset className="grid gap-1 text-[12.5px] text-equine-inkMuted" data-testid={testid}>
      <legend>Horses</legend>
      {ids.map((id) => (
        <label key={id} className="flex items-center gap-2">
          <input type="checkbox" checked={value.includes(id)}
            onChange={(e) => onChange(e.target.checked ? [...value, id] : value.filter((h) => h !== id))} />
          {names[id]}
        </label>
      ))}
    </fieldset>
  );
}

function ObservationForm({ report, onSaved, onStale, onClose }) {
  const e = useEntry({ report, path: "observations", onSaved, onStale, initial: () => {
    const now = nowDefault();
    return { observed_at: now.shown, observation: "", opened: { observed_at: now } };
  } });
  return (
    <Shell title="Add an observation" testid="specialist-observation-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={valid(e.form.observed_at) && e.form.observation.trim()}
      onSubmit={() => e.send({ observed_at: fromField(e.form, "observed_at"), observation: e.form.observation.trim() })}>
      <label className={label}>When you saw it
        <input type="datetime-local" className={input} value={e.form.observed_at} onChange={e.set("observed_at")} /></label>
      <label className={label}>What you saw, in your own words
        <textarea className={input} rows={3} maxLength={4000} value={e.form.observation} onChange={e.set("observation")} /></label>
    </Shell>
  );
}

function PerformedMoveForm({ report, names, onSaved, onStale, onClose }) {
  const ids = named(report.affected_horse_ids, names);
  const e = useEntry({ report, path: "performed-moves", onSaved, onStale,
    initial: () => {
      const now = nowDefault();
      return { horse_id: ids[0] || "", from_location: "", to_location: "", performed_at: now.shown, planned_move_id: "",
        opened: { performed_at: now } };
    } });
  const plans = (report.planned_moves || []).filter((p) => p.horse_id === e.form.horse_id);
  return (
    <Shell title="Record a move you made yourself" testid="specialist-move-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.horse_id && e.form.from_location.trim() && e.form.to_location.trim() && valid(e.form.performed_at)}
      onSubmit={() => e.send({ horse_id: e.form.horse_id, from_location: e.form.from_location.trim(), to_location: e.form.to_location.trim(),
        performed_at: fromField(e.form, "performed_at"), planned_move_id: e.form.planned_move_id || null })}>
      <p className="text-[12px] text-equine-inkMuted">You are recorded as the person who moved the horse.</p>
      <label className={label}>Horse
        <select className={input} value={e.form.horse_id} onChange={(ev) => { e.set("horse_id")(ev); e.set("planned_move_id")(""); }}>
          {ids.map((id) => <option key={id} value={id}>{names[id]}</option>)}
        </select></label>
      <label className={label}>From<input className={input} maxLength={120} value={e.form.from_location} onChange={e.set("from_location")} /></label>
      <label className={label}>To<input className={input} maxLength={120} value={e.form.to_location} onChange={e.set("to_location")} /></label>
      <label className={label}>When it happened
        <input type="datetime-local" className={input} value={e.form.performed_at} onChange={e.set("performed_at")} /></label>
      {plans.length ? (
        <label className={label}>The planned move this carried out (optional)
          <select className={input} value={e.form.planned_move_id} onChange={e.set("planned_move_id")}>
            <option value="">None</option>
            {plans.map((p) => <option key={p.id} value={p.id}>{`${p.from_location} to ${p.to_location}, planned for ${when(p.planned_for)}`}</option>)}
          </select></label>
      ) : null}
    </Shell>
  );
}

function InstructionForm({ report, names, onSaved, onStale, onClose }) {
  const affected = named(report.affected_horse_ids, names);
  const e = useEntry({ report, path: "instructions", onSaved, onStale,   // a report naming no horse starts on a movement
    initial: () => {
      const now = nowDefault();
      return { kind: affected.length ? "restriction_start" : "movement", text: "", issued_by_name: "", issued_by_role: "",
        issued_at: now.shown, instruction_ref: "", horse_ids: [], opened: { issued_at: now } };
    } });
  const restricted = named(Object.entries(report.restrictions || {}).filter(([, r]) => r.restricted).map(([id]) => id), names);
  // A restriction needs a horse the reader can choose: starting one, a horse on this report; ending one, a horse under one.
  // A kind already chosen stays (a reload may have taken its horses away): it is never swapped for another without a word.
  const kinds = Object.keys(INSTRUCTION_KINDS).filter((k) => k === e.form.kind || (k === "restriction_start" ? affected.length
    : k === "restriction_end" ? restricted.length : true));
  const kind = e.form.kind;
  const choices = kind === "restriction_end" ? restricted : affected;
  const horses = e.form.horse_ids.filter((id) => choices.includes(id));
  const needsHorses = kind === "restriction_start" || kind === "restriction_end";
  return (
    <Shell title="Add an instruction you were given" testid="specialist-instruction-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.text.trim() && e.form.issued_by_name.trim() && e.form.issued_by_role.trim() && valid(e.form.issued_at) && (!needsHorses || horses.length)}
      hint={needsHorses && !horses.length ? (choices.length ? "A restriction needs at least one horse chosen below."
        : "No horse you can choose fits this kind any more (see the report above). Cancel, or choose another kind.") : null}
      onSubmit={() => e.send({ kind, text: e.form.text.trim(), issued_by_name: e.form.issued_by_name.trim(),
        issued_by_role: e.form.issued_by_role.trim(), issued_at: fromField(e.form, "issued_at"),
        instruction_ref: e.form.instruction_ref.trim() || null, horse_ids: horses })}>
      <p className="text-[12px] text-equine-inkMuted">Enter it as the qualified person gave it. It is recorded as entered by you.</p>
      <label className={label}>Kind
        <select className={input} value={kind} onChange={(ev) => { e.set("kind")(ev); e.set("horse_ids")([]); }} data-testid="specialist-instruction-kind">
          {kinds.map((k) => <option key={k} value={k}>{INSTRUCTION_KINDS[k]}</option>)}
        </select></label>
      {!affected.length ? (
        <p className="text-[12px] text-equine-inkMuted" data-testid="specialist-instruction-no-restriction">
          A restriction is not offered: it needs a horse from this report that is in your horse list.
        </p>
      ) : null}
      <label className={label}>The instruction
        <textarea className={input} rows={2} maxLength={4000} value={e.form.text} onChange={e.set("text")} /></label>
      <label className={label}>Given by<input className={input} maxLength={120} value={e.form.issued_by_name} onChange={e.set("issued_by_name")} /></label>
      <label className={label}>Their role<input className={input} maxLength={120} value={e.form.issued_by_role} onChange={e.set("issued_by_role")} /></label>
      <label className={label}>When it was given
        <input type="datetime-local" className={input} value={e.form.issued_at} onChange={e.set("issued_at")} /></label>
      <label className={label}>Their reference (optional)
        <input className={input} maxLength={200} value={e.form.instruction_ref} onChange={e.set("instruction_ref")} /></label>
      {choices.length ? <HorsePicks ids={choices} names={names} value={horses} onChange={e.set("horse_ids")} testid="specialist-instruction-horses" /> : null}
    </Shell>
  );
}

function PlannedMoveForm({ report, names, onSaved, onStale, onClose }) {
  const ids = named(report.affected_horse_ids, names);
  const e = useEntry({ report, path: "planned-moves", onSaved, onStale,
    initial: () => {
      const now = nowDefault();
      return { horse_id: ids[0] || "", from_location: "", to_location: "", planned_for: now.shown, instruction_id: "",
        opened: { planned_for: now } };
    } });
  return (
    <Shell title="Plan a move" testid="specialist-plan-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.horse_id && e.form.from_location.trim() && e.form.to_location.trim() && valid(e.form.planned_for)}
      onSubmit={() => e.send({ horse_id: e.form.horse_id, from_location: e.form.from_location.trim(), to_location: e.form.to_location.trim(),
        planned_for: fromField(e.form, "planned_for"), instruction_id: e.form.instruction_id || null })}>
      <p className="text-[12px] text-equine-inkMuted">A plan is not a move. Whoever moves the horse records the move themselves, and can link it to this plan.</p>
      <label className={label}>Horse
        <select className={input} value={e.form.horse_id} onChange={e.set("horse_id")}>
          {ids.map((id) => <option key={id} value={id}>{names[id]}</option>)}
        </select></label>
      <label className={label}>From<input className={input} maxLength={120} value={e.form.from_location} onChange={e.set("from_location")} /></label>
      <label className={label}>To<input className={input} maxLength={120} value={e.form.to_location} onChange={e.set("to_location")} /></label>
      <label className={label}>Planned for
        <input type="datetime-local" className={input} value={e.form.planned_for} onChange={e.set("planned_for")} /></label>
      {(report.instructions || []).length ? (
        <label className={label}>The instruction it follows (optional)
          <select className={input} value={e.form.instruction_id} onChange={e.set("instruction_id")}>
            <option value="">None</option>
            {report.instructions.map((i) => <option key={i.id} value={i.id}>{`${INSTRUCTION_KINDS[i.kind] || i.kind}: ${i.text.slice(0, 60)}`}</option>)}
          </select></label>
      ) : null}
    </Shell>
  );
}

function HandoffForm({ report, onSaved, onStale, onClose }) {
  const current = report.handoff;
  const states = HANDOFF_ORDER.slice(current ? HANDOFF_ORDER.indexOf(current.state) : 0);
  const e = useEntry({ report, path: "handoff", onSaved, onStale, initial: () => {
    // A recorded time is sent back as it was while its field still shows it (fromField).
    const recorded = (k) => (current?.[k] ? { shown: localFrom(current[k]), at: current[k] } : null);
    const opened = { sent_at: recorded("sent_at"), acknowledged_at: recorded("acknowledged_at") };
    return { authority_name: current?.authority_name || "", state: states[0], channel: current?.channel || "",
      sent_at: opened.sent_at?.shown || "", evidence_ref: current?.evidence_ref || "",
      acknowledged_at: opened.acknowledged_at?.shown || "", acknowledgement_ref: current?.acknowledgement_ref || "", opened };
  } });
  const handoffNow = JSON.stringify(current || null);
  const seenHandoff = useRef(handoffNow);
  const { restart } = e;
  useEffect(() => {   // another lead moved the handoff on (a stale save reloads the report): start from where it now stands
    if (seenHandoff.current === handoffNow) return;
    seenHandoff.current = handoffNow;
    restart("The recorded handoff changed, so the form now starts from it. If it shows what you entered, your save went through; otherwise check it, then save.");
  }, [handoffNow, restart]);
  const chosen = states.includes(e.form.state) ? e.form.state : states[0];
  const sent = chosen !== "draft";
  const acked = chosen === "acknowledged";
  const ready = e.form.authority_name.trim()
    && (!sent || (e.form.channel.trim() && valid(e.form.sent_at) && e.form.evidence_ref.trim()))
    && (!acked || (valid(e.form.acknowledged_at) && e.form.acknowledgement_ref.trim()));
  // The fields show only minutes, so a recorded time read back from its field would lose its seconds and could move.
  const sentAt = fromField(e.form, "sent_at");
  const ackedAt = fromField(e.form, "acknowledged_at");
  const body = { authority_name: e.form.authority_name.trim(), state: chosen,
    channel: sent ? e.form.channel.trim() : null, sent_at: sent ? sentAt : null,
    evidence_ref: sent ? e.form.evidence_ref.trim() : null,
    acknowledged_at: acked ? ackedAt : null,
    acknowledgement_ref: acked ? e.form.acknowledgement_ref.trim() : null };
  // The server records an unchanged handoff again as a new entry under this person, so the one already recorded (after
  // a restart, perhaps this person's own save whose answer was lost) is not offered for saving.
  const same = Boolean(current) && Object.keys(body).every((k) => sameValue(k, body[k], current[k]));
  return (
    <Shell title="Record the handoff to the authority" testid="specialist-handoff-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={ready && !same} hint={same ? "This is the handoff as recorded. Change something to record a new entry." : null}
      onSubmit={() => e.send(body)}>
      <p className="text-[12px] text-equine-inkMuted">Sent means it actually went, with proof of sending; acknowledged means the authority replied. A handoff never goes back a step.</p>
      <label className={label}>Authority<input className={input} maxLength={200} value={e.form.authority_name} onChange={e.set("authority_name")} /></label>
      <label className={label}>Where it stands
        <select className={input} value={chosen} onChange={e.set("state")} data-testid="specialist-handoff-state">
          {states.map((s) => <option key={s} value={s}>{HANDOFF[s]}</option>)}
        </select></label>
      {sent ? <>
        <label className={label}>How it was sent<input className={input} maxLength={60} value={e.form.channel} onChange={e.set("channel")} /></label>
        <label className={label}>When it was sent
          <input type="datetime-local" className={input} value={e.form.sent_at}
            onChange={e.set("sent_at")} /></label>
        <label className={label}>Proof of sending (a reference)
          <input className={input} maxLength={200} value={e.form.evidence_ref} onChange={e.set("evidence_ref")} /></label>
      </> : null}
      {acked ? <>
        <label className={label}>When the authority acknowledged it
          <input type="datetime-local" className={input} value={e.form.acknowledged_at}
            onChange={e.set("acknowledged_at")} /></label>
        <label className={label}>Their acknowledgement (a reference)
          <input className={input} maxLength={200} value={e.form.acknowledgement_ref} onChange={e.set("acknowledgement_ref")} /></label>
      </> : null}
    </Shell>
  );
}

// Times are compared as instants: the server writes "+00:00" where the browser writes "Z".
function sameValue(key, a, b) {
  if ((a ?? null) === null || (b ?? null) === null) return (a ?? null) === (b ?? null);
  if (key.endsWith("_at")) return Date.parse(a) === Date.parse(b);
  return a === b;
}

function localFrom(iso) {
  return iso ? localInput(Date.parse(iso)) : "";
}

// A new report has no version to protect it, so its operation id is the only guard against saving it twice. The id is
// held for this person and incident (outside the panel, see heldOperations) and kept through edits, Cancel and
// refusals (a refusal writes nothing, but an earlier attempt whose answer was lost may have saved with it) until a save
// succeeds. If an earlier attempt did save and the details have
// since changed, the server refuses the reused id: the list is read again to show that report, and what was typed stays,
// with a new id, in case it is a different report.
function NewReportForm({ incidentId, horseId, horses, operation, onAnswered, onUncertain, onCreated, onSavedEarlier, onClose }) {
  const names = Object.fromEntries(horses.map((h) => [h.id, h.name]));
  const [form, setFormState] = useState(() => {
    const now = nowDefault();
    return { kind: "disease_biosecurity", observed_at: now.shown, observation: "", horse_ids: [], locations: "",
      opened: { observed_at: now } };
  });
  // The incident's horse is chosen to start with, once its name is known (the horse list may arrive after the form opens).
  const knowsHorse = Boolean(horseId && names[horseId]);
  const preset = useRef(false);
  useEffect(() => {
    if (!knowsHorse || preset.current) return;
    preset.current = true;
    setFormState((f) => (f.horse_ids.length ? f : { ...f, horse_ids: [horseId] }));
  }, [knowsHorse, horseId]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (k) => (v) => setFormState((f) => ({ ...f, [k]: v?.target ? v.target.value : v }));
  const places = lines(form.locations);
  const placesOk = places.length <= 50 && places.every((p) => p.length <= 120);
  const ready = valid(form.observed_at) && form.observation.trim() && (form.horse_ids.length || places.length) && placesOk;
  const ids = horses.map((h) => h.id);
  const submit = async () => {
    preset.current = true;   // what was sent stays what is sent: a retry must carry the same details
    setBusy(true); setError(null);
    try {
      const r = await api.post("/specialist-incidents", { operation_id: operation, incident_id: incidentId, kind: form.kind,
        observed_at: fromField(form, "observed_at"), observation: form.observation.trim(), affected_horse_ids: form.horse_ids,
        affected_locations: places });
      onAnswered();
      onCreated(r.data.report);
    } catch (err) {
      const status = err?.response?.status;
      if (err?.response?.data?.detail?.code === "specialist_incident_operation_reused") {
        onAnswered();
        onSavedEarlier();
        setError("Your earlier attempt had already saved a report (the list above is read again to show it), so this was not saved. If this is a different report, save again; otherwise cancel, and add what changed as an observation on it.");
      } else if (status >= 400 && status < 500) {
        setError(errorText(err, "The report could not be saved. Try again."));   // refused: nothing written; the id stays
      } else {
        onUncertain();   // it may have saved: read the list again, and keep the id
        setError("That did not go through. If the report now shows above, it was saved; otherwise save again.");
      }
    } finally {
      setBusy(false);
    }
  };
  return (
    <Shell title="Start a specialist report" testid="specialist-new-form" busy={busy} error={error} onCancel={onClose}
      ready={ready} onSubmit={submit}
      hint={!placesOk ? "Name at most 50 places, each up to 120 characters." : null}>
      <label className={label}>Kind
        <select className={input} value={form.kind} onChange={set("kind")} data-testid="specialist-new-kind">
          {Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select></label>
      <label className={label}>When you saw it
        <input type="datetime-local" className={input} value={form.observed_at} onChange={set("observed_at")} /></label>
      <label className={label}>What you saw, in your own words
        <textarea className={input} rows={3} maxLength={4000} value={form.observation} onChange={set("observation")} data-testid="specialist-new-observation" /></label>
      {ids.length ? <HorsePicks ids={ids} names={names} value={form.horse_ids} onChange={set("horse_ids")} testid="specialist-new-horses" /> : null}
      <label className={label}>Affected places, one per line
        <textarea className={input} rows={2} value={form.locations} onChange={set("locations")} data-testid="specialist-new-locations" /></label>
      <p className="text-[12px] text-equine-inkMuted">Name at least one affected horse or place.</p>
    </Shell>
  );
}

function Report({ report, names, namesKnown, canResolve, onSaved, onStale }) {
  const [open, setOpen] = useState(null);
  const props = { report, names, onSaved: (r) => { setOpen(null); onSaved(r); }, onStale, onClose: () => setOpen(null) };
  const name = (id) => names[id] || (namesKnown ? UNNAMED : NAME_NOT_LOADED);
  const restrictions = Object.entries(report.restrictions || {});
  const handoff = report.handoff;
  // Moves and plans are for a horse the report names, and only one the reader can name is offered.
  const horses = namesKnown && named(report.affected_horse_ids, names).length > 0;
  const plans = Object.fromEntries((report.planned_moves || []).map((p) => [p.id, p]));
  const carried = new Set((report.performed_moves || []).map((m) => m.planned_move_id).filter(Boolean));
  const notThese = ["a filing", report.clinical_clearance_recorded === true ? null : "a clinical clearance",
    report.transport_readiness_recorded === true ? null : "a transport clearance"].filter(Boolean);
  const notText = notThese.length > 1 ? `${notThese.slice(0, -1).join(", ")} or ${notThese[notThese.length - 1]}` : notThese[0];
  const buttons = [["observation", "Add an observation", true], ["move", "Record a move you made", horses],
    ["instruction", "Add an instruction", canResolve && namesKnown], ["plan", "Plan a move", canResolve && horses],
    ["handoff", "Record the handoff", canResolve]];
  return (
    <li className="rounded-lg border border-equine-hairline p-3 text-[13px]" data-testid={`specialist-report-${report.id}`}>
      <div className="text-equine-ivory">{KINDS[report.kind] || report.kind} report</div>
      <div className="text-equine-inkMuted">Started by {report.reported_by?.name || "a team member"}, {when(report.created_at)}</div>
      <div className="text-equine-inkMuted" data-testid="specialist-filing">Filing: {report.filing_status}</div>
      <div className="text-[12px] text-equine-inkMuted" data-testid="specialist-not-clearance">
        This report is not {notText}.
      </div>
      <div className="mt-2 text-equine-inkMuted">
        Affected: {[...report.affected_horse_ids.map(name), ...(report.affected_locations || [])].join(", ")}
      </div>
      {restrictions.length ? (
        <ul className="mt-2" data-testid="specialist-restrictions" aria-label="Restrictions">
          {restrictions.map(([id, r]) => (
            <li key={id} className="text-equine-ivory">{name(id)}: {r.restricted ? `under restriction since ${when(r.since)}` : `restriction ended ${when(r.since)}`}</li>
          ))}
          <li className="text-[12px] text-equine-inkMuted">Only an entered instruction starts or ends a restriction; time passing changes nothing.</li>
        </ul>
      ) : null}
      <Entries title="Observations" rows={report.observations} testid="specialist-observations"
        render={(o) => `${when(o.observed_at)}: ${o.observation} (recorded by ${o.recorded_by?.name || "a team member"})`} />
      <Entries title="Instructions" rows={report.instructions} testid="specialist-instructions"
        render={(i) => `${INSTRUCTION_KINDS[i.kind] || i.kind}: ${i.text}. Given by ${i.issued_by_name} (${i.issued_by_role}), ${when(i.issued_at)}${i.instruction_ref ? `, reference ${i.instruction_ref}` : ""}${(i.horse_ids || []).length ? `, for ${i.horse_ids.map(name).join(", ")}` : ""}. Entered by ${i.recorded_by?.name || "a team member"} as given.`} />
      <Entries title="Planned moves (a plan records no move; moves made are listed apart)" rows={report.planned_moves} testid="specialist-planned"
        render={(p) => `${name(p.horse_id)}: ${p.from_location} to ${p.to_location}, planned for ${when(p.planned_for)} by ${p.recorded_by?.name || "a team member"}${carried.has(p.id) ? ". A move recorded below carried it out" : ". No move recorded for it yet"}`} />
      <Entries title="Moves made" rows={report.performed_moves} testid="specialist-moved"
        render={(m) => `${name(m.horse_id)}: ${m.from_location} to ${m.to_location}, ${when(m.performed_at)}, moved by ${m.performed_by?.name || "a team member"}${plans[m.planned_move_id] ? `, carrying out the plan for ${when(plans[m.planned_move_id].planned_for)}` : ""}`} />
      {handoff ? (
        <div className="mt-2 text-equine-inkMuted" data-testid="specialist-handoff">
          Handoff to {handoff.authority_name}: {HANDOFF[handoff.state] || handoff.state}
          {handoff.sent_at ? `. Sent ${when(handoff.sent_at)} by ${handoff.channel}, proof ${handoff.evidence_ref}` : ""}
          {handoff.acknowledged_at ? `. Acknowledged ${when(handoff.acknowledged_at)}, reference ${handoff.acknowledgement_ref}` : ""}
        </div>
      ) : null}
      {open === null ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {buttons.filter(([, , ok]) => ok).map(([key, text]) => (
            <button key={key} type="button" className="btn-secondary text-[12px] !py-2" onClick={() => setOpen(key)}
              data-testid={`specialist-open-${key}`}>{text}</button>
          ))}
        </div>
      ) : null}
      {open === "observation" ? <ObservationForm {...props} /> : null}
      {open === "move" && horses ? <PerformedMoveForm {...props} /> : null}
      {open === "instruction" && canResolve ? <InstructionForm {...props} /> : null}
      {open === "plan" && canResolve && horses ? <PlannedMoveForm {...props} /> : null}
      {open === "handoff" && canResolve ? <HandoffForm {...props} /> : null}
    </li>
  );
}

function Entries({ title, rows, render, testid }) {
  if (!(rows || []).length) return null;
  return (
    <div className="mt-2">
      <div className="text-[12px] text-equine-inkMuted">{title}</div>
      <ul className="grid gap-1" data-testid={testid}>
        {rows.map((row) => <li key={row.id} className="text-equine-ivory">{render(row)}</li>)}
      </ul>
    </div>
  );
}

export default function SpecialistReportsPanel({ incidentId, horseId }) {
  const { user } = useAuth();
  const canEvidence = can(user, "incident:evidence");
  const canResolve = canEvidence && can(user, "incident:resolve");
  // Nothing shows until one list has been read: where the switch is off the read answers 404, and a read that fails
  // for any other reason cannot tell, so it shows nothing either. Once shown, a failed read keeps the reports (and any
  // open form) and says so.
  const [state, setState] = useState({ seen: false, rows: [], error: null });
  const [horses, setHorses] = useState({ known: false, list: [], failed: false });
  const [starting, setStarting] = useState(false);
  const holdKey = `${user?.id || ""}:${incidentId}`;
  const [createOp, setCreateOp] = useState(() => heldOperations.get(holdKey) || newOperation());
  useEffect(() => { heldOperations.set(holdKey, createOp); }, [holdKey, createOp]);
  const load = useCallback(() => {
    if (!canEvidence) return;
    api.get(`/incidents/${incidentId}/specialist-reports`)
      .then((r) => setState((s) => (Array.isArray(r?.data) ? { seen: true, rows: r.data, error: null } : s)))
      .catch((e) => setState((s) => (s.seen ? { ...s, error: errorText(e, "Specialist reports could not be read again.") } : s)));
  }, [canEvidence, incidentId]);
  useEffect(() => { load(); }, [load]);
  const on = state.seen;
  useEffect(() => {
    if (!on) return;
    api.get("/horses", withMergedHorses())
      .then((r) => setHorses({ known: true, list: Array.isArray(r?.data) ? r.data : r?.data?.items || [], failed: false }))
      .catch(() => setHorses({ known: false, list: [], failed: true }));
  }, [on]);
  const names = useMemo(() => Object.fromEntries(horses.list.map((h) => [h.id, h.name])), [horses]);
  const pickable = useMemo(() => horses.list.filter((h) => !isMergedHorse(h)), [horses]);
  if (!canEvidence || !on) return null;
  const replace = (report) => setState((s) => ({ ...s, rows: s.rows.some((r) => r.id === report.id)
    ? s.rows.map((r) => (r.id === report.id ? report : r)) : [...s.rows, report] }));
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4 lg:col-span-3" data-testid="specialist-reports">
      <div className="label-eyebrow mb-2">Specialist reports</div>
      <p className="text-[12.5px] text-equine-inkMuted">Disease, quarantine, fire, weather and evacuation facts for this incident: what was seen, the instructions given, planned and actual moves, and any handoff to an authority.</p>
      {state.error ? (
        <div className="mt-2" data-testid="specialist-reports-error">
          <p role="alert" className="text-[13px] text-equine-inkMuted">{state.error}</p>
          <button type="button" className="btn-secondary text-[12px] !py-2 mt-1" onClick={load}>Try again</button>
        </div>
      ) : null}
      {horses.failed ? (
        <p role="alert" className="mt-2 text-[13px] text-equine-inkMuted" data-testid="specialist-horses-error">
          Horse names could not be loaded, so no horse can be chosen: moves, plans and instructions are not offered, and a
          new report can name places only. Reload the page to choose horses.
        </p>
      ) : null}
      {!state.rows.length ? <p className="mt-2 text-[13px] text-equine-inkMuted" data-testid="specialist-reports-empty">No specialist report yet.</p> : (
        <ul className="mt-3 grid gap-3">
          {state.rows.map((report) => (
            <Report key={report.id} report={report} names={names} namesKnown={horses.known} canResolve={canResolve} onSaved={replace} onStale={load} />
          ))}
        </ul>
      )}
      {starting ? (
        <NewReportForm incidentId={incidentId} horseId={horseId} horses={pickable} operation={createOp}
          onAnswered={() => setCreateOp(newOperation())} onUncertain={load}
          onCreated={(report) => { setStarting(false); replace(report); }}
          onSavedEarlier={load}
          onClose={() => setStarting(false)} />
      ) : (
        <button type="button" className="btn-secondary text-[12px] !py-2 mt-3" onClick={() => setStarting(true)}
          data-testid="specialist-start">Start a specialist report</button>
      )}
    </section>
  );
}
