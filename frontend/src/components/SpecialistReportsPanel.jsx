// FF-41-R005: specialist reports on one incident (core/specialist_incidents.py, routes/specialist_incidents.py).
// The routes are mounted only where CARE_SPECIALIST_INCIDENTS_ENABLED is on; anywhere else the list answers 404 and
// this panel shows nothing. A report records facts only: it never infers a diagnosis, a clearance or transport
// readiness; only an entered instruction starts or ends a restriction; a planned move stays a plan; a handoff is sent
// or acknowledged only with its evidence.
import React, { useCallback, useEffect, useMemo, useState } from "react";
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
const localNow = () => {
  const d = new Date();
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
};
const instant = (local) => (local ? new Date(local).toISOString() : null);
const lines = (text) => text.split("\n").map((l) => l.trim()).filter(Boolean);
const STALE = "This report changed meanwhile. It now shows the latest entries; check them, then save again.";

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
      if (err?.response?.data?.detail?.code === "specialist_incident_stale") {
        setError(STALE);
        onStale();
      } else {
        setError(errorText(err, "That did not go through. Try again."));
      }
    } finally {
      setBusy(false);
    }
  };
  return { form, set, send, busy, error };
}

function Shell({ title, onSubmit, busy, ready, error, onCancel, children, testid }) {
  return (
    <form className="mt-3 grid gap-2 rounded-lg border border-equine-hairline p-3" aria-label={title} data-testid={testid}
      onSubmit={(e) => { e.preventDefault(); onSubmit(); }}>
      <div className="text-[13px] text-equine-ivory">{title}</div>
      {children}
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
          {names[id] || "A horse"}
        </label>
      ))}
    </fieldset>
  );
}

function ObservationForm({ report, onSaved, onStale, onClose }) {
  const e = useEntry({ report, path: "observations", initial: () => ({ observed_at: localNow(), observation: "" }), onSaved, onStale });
  return (
    <Shell title="Add an observation" testid="specialist-observation-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.observed_at && e.form.observation.trim()}
      onSubmit={() => e.send({ observed_at: instant(e.form.observed_at), observation: e.form.observation.trim() })}>
      <label className={label}>When you saw it
        <input type="datetime-local" className={input} value={e.form.observed_at} onChange={e.set("observed_at")} /></label>
      <label className={label}>What you saw, in your own words
        <textarea className={input} rows={3} maxLength={4000} value={e.form.observation} onChange={e.set("observation")} /></label>
    </Shell>
  );
}

function PerformedMoveForm({ report, names, onSaved, onStale, onClose }) {
  const e = useEntry({ report, path: "performed-moves", onSaved, onStale,
    initial: () => ({ horse_id: report.affected_horse_ids[0] || "", from_location: "", to_location: "", performed_at: localNow(), planned_move_id: "" }) });
  const plans = (report.planned_moves || []).filter((p) => p.horse_id === e.form.horse_id);
  return (
    <Shell title="Record a move you made yourself" testid="specialist-move-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.horse_id && e.form.from_location.trim() && e.form.to_location.trim() && e.form.performed_at}
      onSubmit={() => e.send({ horse_id: e.form.horse_id, from_location: e.form.from_location.trim(), to_location: e.form.to_location.trim(),
        performed_at: instant(e.form.performed_at), planned_move_id: e.form.planned_move_id || null })}>
      <p className="text-[12px] text-equine-inkMuted">You are recorded as the person who moved the horse.</p>
      <label className={label}>Horse
        <select className={input} value={e.form.horse_id} onChange={(ev) => { e.set("horse_id")(ev); e.set("planned_move_id")(""); }}>
          {report.affected_horse_ids.map((id) => <option key={id} value={id}>{names[id] || "A horse"}</option>)}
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
  const e = useEntry({ report, path: "instructions", onSaved, onStale,
    initial: () => ({ kind: "restriction_start", text: "", issued_by_name: "", issued_by_role: "", issued_at: localNow(), instruction_ref: "", horse_ids: [] }) });
  const restricted = Object.entries(report.restrictions || {}).filter(([, r]) => r.restricted).map(([id]) => id);
  const choices = e.form.kind === "restriction_end" ? restricted : report.affected_horse_ids;
  const horses = e.form.horse_ids.filter((id) => choices.includes(id));
  const needsHorses = e.form.kind === "restriction_start" || e.form.kind === "restriction_end";
  return (
    <Shell title="Add an instruction you were given" testid="specialist-instruction-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.text.trim() && e.form.issued_by_name.trim() && e.form.issued_by_role.trim() && e.form.issued_at && (!needsHorses || horses.length)}
      onSubmit={() => e.send({ kind: e.form.kind, text: e.form.text.trim(), issued_by_name: e.form.issued_by_name.trim(),
        issued_by_role: e.form.issued_by_role.trim(), issued_at: instant(e.form.issued_at),
        instruction_ref: e.form.instruction_ref.trim() || null, horse_ids: horses })}>
      <p className="text-[12px] text-equine-inkMuted">Enter it as the qualified person gave it. It is recorded as entered by you.</p>
      <label className={label}>Kind
        <select className={input} value={e.form.kind} onChange={e.set("kind")} data-testid="specialist-instruction-kind">
          {Object.entries(INSTRUCTION_KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select></label>
      <label className={label}>The instruction
        <textarea className={input} rows={2} maxLength={4000} value={e.form.text} onChange={e.set("text")} /></label>
      <label className={label}>Given by<input className={input} maxLength={120} value={e.form.issued_by_name} onChange={e.set("issued_by_name")} /></label>
      <label className={label}>Their role<input className={input} maxLength={120} value={e.form.issued_by_role} onChange={e.set("issued_by_role")} /></label>
      <label className={label}>When it was given
        <input type="datetime-local" className={input} value={e.form.issued_at} onChange={e.set("issued_at")} /></label>
      <label className={label}>Their reference (optional)
        <input className={input} maxLength={200} value={e.form.instruction_ref} onChange={e.set("instruction_ref")} /></label>
      {choices.length ? <HorsePicks ids={choices} names={names} value={horses} onChange={e.set("horse_ids")} testid="specialist-instruction-horses" />
        : e.form.kind === "restriction_end" ? <p className="text-[12.5px] text-equine-inkMuted">No horse on this report is under a recorded restriction.</p> : null}
    </Shell>
  );
}

function PlannedMoveForm({ report, names, onSaved, onStale, onClose }) {
  const e = useEntry({ report, path: "planned-moves", onSaved, onStale,
    initial: () => ({ horse_id: report.affected_horse_ids[0] || "", from_location: "", to_location: "", planned_for: localNow(), instruction_id: "" }) });
  return (
    <Shell title="Plan a move" testid="specialist-plan-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={e.form.horse_id && e.form.from_location.trim() && e.form.to_location.trim() && e.form.planned_for}
      onSubmit={() => e.send({ horse_id: e.form.horse_id, from_location: e.form.from_location.trim(), to_location: e.form.to_location.trim(),
        planned_for: instant(e.form.planned_for), instruction_id: e.form.instruction_id || null })}>
      <p className="text-[12px] text-equine-inkMuted">A plan is not a move: when the horse is moved, record that move separately.</p>
      <label className={label}>Horse
        <select className={input} value={e.form.horse_id} onChange={e.set("horse_id")}>
          {report.affected_horse_ids.map((id) => <option key={id} value={id}>{names[id] || "A horse"}</option>)}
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
  const e = useEntry({ report, path: "handoff", onSaved, onStale, initial: () => ({
    authority_name: current?.authority_name || "", state: states[0], channel: current?.channel || "",
    sent_at: current?.sent_at ? localFrom(current.sent_at) : "", evidence_ref: current?.evidence_ref || "",
    acknowledged_at: "", acknowledgement_ref: "" }) });
  const sent = e.form.state !== "draft";
  const acked = e.form.state === "acknowledged";
  const ready = e.form.authority_name.trim()
    && (!sent || (e.form.channel.trim() && e.form.sent_at && e.form.evidence_ref.trim()))
    && (!acked || (e.form.acknowledged_at && e.form.acknowledgement_ref.trim()));
  return (
    <Shell title="Record the handoff to the authority" testid="specialist-handoff-form" busy={e.busy} error={e.error} onCancel={onClose}
      ready={ready}
      onSubmit={() => e.send({ authority_name: e.form.authority_name.trim(), state: e.form.state,
        channel: sent ? e.form.channel.trim() : null, sent_at: sent ? instant(e.form.sent_at) : null,
        evidence_ref: sent ? e.form.evidence_ref.trim() : null,
        acknowledged_at: acked ? instant(e.form.acknowledged_at) : null,
        acknowledgement_ref: acked ? e.form.acknowledgement_ref.trim() : null })}>
      <p className="text-[12px] text-equine-inkMuted">Sent means it actually went, with proof of sending; acknowledged means the authority replied. A handoff never goes back a step.</p>
      <label className={label}>Authority<input className={input} maxLength={200} value={e.form.authority_name} onChange={e.set("authority_name")} /></label>
      <label className={label}>Where it stands
        <select className={input} value={e.form.state} onChange={e.set("state")} data-testid="specialist-handoff-state">
          {states.map((s) => <option key={s} value={s}>{HANDOFF[s]}</option>)}
        </select></label>
      {sent ? <>
        <label className={label}>How it was sent<input className={input} maxLength={60} value={e.form.channel} onChange={e.set("channel")} /></label>
        <label className={label}>When it was sent
          <input type="datetime-local" className={input} value={e.form.sent_at} onChange={e.set("sent_at")} /></label>
        <label className={label}>Proof of sending (a reference)
          <input className={input} maxLength={200} value={e.form.evidence_ref} onChange={e.set("evidence_ref")} /></label>
      </> : null}
      {acked ? <>
        <label className={label}>When the authority acknowledged it
          <input type="datetime-local" className={input} value={e.form.acknowledged_at} onChange={e.set("acknowledged_at")} /></label>
        <label className={label}>Their acknowledgement (a reference)
          <input className={input} maxLength={200} value={e.form.acknowledgement_ref} onChange={e.set("acknowledgement_ref")} /></label>
      </> : null}
    </Shell>
  );
}

function localFrom(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
  return d.toISOString().slice(0, 16);
}

function NewReportForm({ incidentId, horseId, horses, onCreated, onClose }) {
  const [form, setFormState] = useState(() => ({ kind: "disease_biosecurity", observed_at: localNow(), observation: "",
    horse_ids: horseId ? [horseId] : [], locations: "" }));
  const [operation, setOperation] = useState(newOperation);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (k) => (v) => { setFormState((f) => ({ ...f, [k]: v?.target ? v.target.value : v })); setOperation(newOperation()); };
  const places = lines(form.locations);
  const ready = form.observed_at && form.observation.trim() && (form.horse_ids.length || places.length)
    && places.length <= 50 && places.every((p) => p.length <= 120);
  const names = Object.fromEntries(horses.map((h) => [h.id, h.name]));
  const ids = [...new Set([...(horseId ? [horseId] : []), ...horses.map((h) => h.id)])];
  const submit = async () => {
    setBusy(true); setError(null);
    try {
      const r = await api.post("/specialist-incidents", { operation_id: operation, incident_id: incidentId, kind: form.kind,
        observed_at: instant(form.observed_at), observation: form.observation.trim(), affected_horse_ids: form.horse_ids,
        affected_locations: places });
      onCreated(r.data.report);
    } catch (err) {
      setError(errorText(err, "The report could not be saved. Try again."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Shell title="Start a specialist report" testid="specialist-new-form" busy={busy} error={error} onCancel={onClose}
      ready={ready} onSubmit={submit}>
      <label className={label}>Kind
        <select className={input} value={form.kind} onChange={set("kind")} data-testid="specialist-new-kind">
          {Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select></label>
      <label className={label}>When you saw it
        <input type="datetime-local" className={input} value={form.observed_at} onChange={set("observed_at")} /></label>
      <label className={label}>What you saw, in your own words
        <textarea className={input} rows={3} maxLength={4000} value={form.observation} onChange={set("observation")} data-testid="specialist-new-observation" /></label>
      <HorsePicks ids={ids} names={names} value={form.horse_ids} onChange={set("horse_ids")} testid="specialist-new-horses" />
      <label className={label}>Affected places, one per line
        <textarea className={input} rows={2} value={form.locations} onChange={set("locations")} data-testid="specialist-new-locations" /></label>
      <p className="text-[12px] text-equine-inkMuted">Name at least one affected horse or place.</p>
    </Shell>
  );
}

function Report({ report, names, canResolve, onSaved, onStale }) {
  const [open, setOpen] = useState(null);
  const props = { report, names, onSaved: (r) => { setOpen(null); onSaved(r); }, onStale, onClose: () => setOpen(null) };
  const name = (id) => names[id] || "A horse";
  const restrictions = Object.entries(report.restrictions || {});
  const handoff = report.handoff;
  const horses = report.affected_horse_ids.length > 0;   // moves are for a horse the report names
  const buttons = [["observation", "Add an observation", true], ["move", "Record a move you made", horses],
    ["instruction", "Add an instruction", canResolve], ["plan", "Plan a move", canResolve && horses],
    ["handoff", "Record the handoff", canResolve]];
  return (
    <li className="rounded-lg border border-equine-hairline p-3 text-[13px]" data-testid={`specialist-report-${report.id}`}>
      <div className="text-equine-ivory">{KINDS[report.kind] || report.kind} report</div>
      <div className="text-equine-inkMuted">Started by {report.reported_by?.name || "a team member"}, {when(report.created_at)}</div>
      <div className="text-equine-inkMuted" data-testid="specialist-filing">Filing: {report.filing_status}</div>
      <div className="text-[12px] text-equine-inkMuted">This report is not a filing, a clinical clearance or a transport clearance.</div>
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
      <Entries title="Planned moves (not yet a record of a move)" rows={report.planned_moves} testid="specialist-planned"
        render={(p) => `${name(p.horse_id)}: ${p.from_location} to ${p.to_location}, planned for ${when(p.planned_for)} by ${p.recorded_by?.name || "a team member"}`} />
      <Entries title="Moves made" rows={report.performed_moves} testid="specialist-moved"
        render={(m) => `${name(m.horse_id)}: ${m.from_location} to ${m.to_location}, ${when(m.performed_at)}, moved by ${m.performed_by?.name || "a team member"}`} />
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
  const [state, setState] = useState({ loading: true, rows: null, error: null });
  const [horses, setHorses] = useState([]);
  const [starting, setStarting] = useState(false);
  const load = useCallback(() => {
    if (!canEvidence) return;
    api.get(`/incidents/${incidentId}/specialist-reports`)
      .then((r) => setState({ loading: false, rows: Array.isArray(r?.data) ? r.data : null, error: null }))
      .catch((e) => {
        const status = e?.response?.status;
        setState({ loading: false, rows: null,
          error: status === 404 || status === 403 ? null : errorText(e, "Specialist reports could not be loaded.") });
      });
  }, [canEvidence, incidentId]);
  useEffect(() => { load(); }, [load]);
  const on = Array.isArray(state.rows);
  useEffect(() => {
    if (!on) return;
    api.get("/horses", withMergedHorses())
      .then((r) => setHorses(Array.isArray(r?.data) ? r.data : r?.data?.items || []))
      .catch(() => setHorses([]));
  }, [on]);
  const names = useMemo(() => Object.fromEntries(horses.map((h) => [h.id, h.name])), [horses]);
  const pickable = useMemo(() => horses.filter((h) => !isMergedHorse(h)), [horses]);
  if (!canEvidence || state.loading) return null;
  if (!on) {
    return state.error ? (
      <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4 lg:col-span-3" data-testid="specialist-reports-error">
        <p role="alert" className="text-[13px] text-equine-inkMuted">{state.error}</p>
        <button type="button" className="btn-secondary text-[12px] !py-2 mt-2" onClick={load}>Try again</button>
      </section>
    ) : null;
  }
  const replace = (report) => setState((s) => ({ ...s, rows: s.rows.some((r) => r.id === report.id)
    ? s.rows.map((r) => (r.id === report.id ? report : r)) : [...s.rows, report] }));
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-soft/40 p-4 lg:col-span-3" data-testid="specialist-reports">
      <div className="label-eyebrow mb-2">Specialist reports</div>
      <p className="text-[12.5px] text-equine-inkMuted">Disease, quarantine, fire, weather and evacuation facts for this incident: what was seen, the instructions given, planned and actual moves, and any handoff to an authority.</p>
      {!state.rows.length ? <p className="mt-2 text-[13px] text-equine-inkMuted" data-testid="specialist-reports-empty">No specialist report yet.</p> : (
        <ul className="mt-3 grid gap-3">
          {state.rows.map((report) => (
            <Report key={report.id} report={report} names={names} canResolve={canResolve} onSaved={replace} onStale={load} />
          ))}
        </ul>
      )}
      {starting ? (
        <NewReportForm incidentId={incidentId} horseId={horseId} horses={pickable}
          onCreated={(report) => { setStarting(false); replace(report); }} onClose={() => setStarting(false)} />
      ) : (
        <button type="button" className="btn-secondary text-[12px] !py-2 mt-3" onClick={() => setStarting(true)}
          data-testid="specialist-start">Start a specialist report</button>
      )}
    </section>
  );
}
