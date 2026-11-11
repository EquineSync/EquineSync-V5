import React, { useRef, useState } from "react";
import { CATEGORY_LABEL, EMPTY_TIMING, OUTCOME_LABEL, dateProblem, newOperationId, timingBody, timingComplete, timingForm, timingProblem } from "../lib/providerVisits";

// The forms on the provider's Visits and requests page. Each hands its body to the page, which sends it, and
// closes only when the page says it was saved, so what was typed survives a refusal.
export const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";
const LABEL = "block text-[12.5px] text-equine-inkMuted";
const MAX_WORDS = 500;   // core.provider_visits keeps this much of a reason

function TimingFields({ value, onChange }) {
  const set = (key) => (event) => onChange({ ...value, [key]: event.target.value });
  return (
    <>
      <label className={LABEL}>When
        <select className={FIELD} value={value.mode} onChange={set("mode")} data-testid="visit-timing-mode">
          <option value="day">A day</option>
          <option value="window">A window</option>
          <option value="exact">An exact time</option>
        </select>
      </label>
      {value.mode === "day" && <label className={LABEL}>Day<input type="date" className={FIELD} value={value.day} onChange={set("day")} data-testid="visit-timing-day" /></label>}
      {value.mode === "window" && (
        <div className="grid sm:grid-cols-2 gap-3">
          <label className={LABEL}>From<input type="datetime-local" className={FIELD} value={value.window_start} onChange={set("window_start")} data-testid="visit-timing-from" /></label>
          <label className={LABEL}>To<input type="datetime-local" className={FIELD} value={value.window_end} onChange={set("window_end")} data-testid="visit-timing-to" /></label>
        </div>
      )}
      {value.mode === "exact" && <label className={LABEL}>At<input type="datetime-local" className={FIELD} value={value.at} onChange={set("at")} data-testid="visit-timing-at" /></label>}
      {timingProblem(value) && <p className="text-[12.5px] text-equine-clay" role="status">{timingProblem(value)}</p>}
    </>
  );
}

export const FormNotice = ({ children }) => (children
  ? <p className="text-sm text-equine-clay break-words" role="status" data-testid="provider-visits-notice">{children}</p> : null);

export function PlanVisitForm({ horses, category: firstCategory, modes = false, busy, saving, notice, onPlan, onClose }) {
  const [chosen, setChosen] = useState(() => (horses.length === 1 ? [horses[0].id] : []));
  const [category, setCategory] = useState(firstCategory);
  const [service, setService] = useState("");
  const [timing, setTiming] = useState(EMPTY_TIMING);
  const [visitMode, setVisitMode] = useState("in_person");   // offered only with PROVIDER_FEATURES=visit_modes on
  // The id follows what is being sent: a retry of the same visit replays it, and a changed one is a new visit,
  // never the old one returned.
  const attempt = useRef(null);
  const toggle = (id) => setChosen((before) => (before.includes(id) ? before.filter((one) => one !== id) : [...before, id]));
  // A reload can take a horse off the list, and a horse that isn't shown can't be unticked, so it is never sent.
  const picked = horses.filter((horse) => chosen.includes(horse.id));
  const barns = new Set(picked.map((horse) => horse.barn_id));
  const ready = picked.length > 0 && barns.size === 1 && service.trim() && timingComplete(timing);

  const submit = async (event) => {
    event.preventDefault();
    if (!ready) return;
    const body = { horse_ids: picked.map((horse) => horse.id), category, service: service.trim(), timing: timingBody(timing),
      ...(modes ? { visit_mode: visitMode } : {}) };
    const key = JSON.stringify(body);
    if (attempt.current?.key !== key) attempt.current = { key, id: newOperationId() };
    if (await onPlan({ ...body, operation_id: attempt.current.id })) onClose();
  };

  return (
    <form className="mb-5 max-w-xl space-y-3" onSubmit={submit} data-testid="plan-visit-form">
      <fieldset>
        <legend className={LABEL}>Horses</legend>
        <div className="mt-1 space-y-1">
          {horses.map((horse) => (
            <label key={horse.id} className="flex items-center gap-2 text-sm text-equine-ink break-words">
              <input type="checkbox" checked={chosen.includes(horse.id)} onChange={() => toggle(horse.id)} />
              {horse.name}
            </label>
          ))}
        </div>
      </fieldset>
      {barns.size > 1 && <p className="text-[12.5px] text-equine-clay" role="status">One visit covers horses in one barn.</p>}
      <label className={LABEL}>Type
        <select className={FIELD} value={category} onChange={(event) => setCategory(event.target.value)} data-testid="plan-visit-category">
          {Object.entries(CATEGORY_LABEL).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label className={LABEL}>Service
        <input className={FIELD} maxLength={200} value={service} onChange={(event) => setService(event.target.value)} data-testid="plan-visit-service" />
      </label>
      {modes && (
        <label className={LABEL}>Where
          <select className={FIELD} value={visitMode} onChange={(event) => setVisitMode(event.target.value)} data-testid="plan-visit-mode">
            <option value="in_person">In person</option>
            <option value="virtual">Virtual</option>
          </select>
        </label>
      )}
      <TimingFields value={timing} onChange={setTiming} />
      <FormNotice>{notice}</FormNotice>
      <div className="flex gap-2 flex-wrap">
        <button type="submit" className="btn-secondary" disabled={busy || !ready} data-testid="plan-visit-save">{saving ? "Saving..." : "Plan the visit"}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>Close</button>
      </div>
    </form>
  );
}

export function RescheduleForm({ visit, busy, saving, onSave, onClose }) {
  const [timing, setTiming] = useState(() => timingForm(visit.timing));
  const [reason, setReason] = useState("");
  // The same time isn't a change. It also keeps an untouched form from moving a visit: a local time can't say which
  // of the two 1:30s it means on the night the clocks go back.
  const ready = timingComplete(timing) && JSON.stringify(timing) !== JSON.stringify(timingForm(visit.timing));
  const submit = async (event) => {
    event.preventDefault();
    if (!ready) return;
    if (await onSave({ timing: timingBody(timing), reason: reason.trim() || null, expected_revision: visit.revision })) onClose();
  };
  return (
    <form className="mt-3 max-w-xl space-y-3" onSubmit={submit} data-testid={`reschedule-form-${visit.id}`}>
      <TimingFields value={timing} onChange={setTiming} />
      <label className={LABEL}>Reason (optional, only you see this)
        <input className={FIELD} maxLength={MAX_WORDS} value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>
      <div className="flex gap-2 flex-wrap">
        <button type="submit" className="btn-secondary" disabled={busy || !ready} data-testid={`reschedule-save-${visit.id}`}>{saving ? "Saving..." : "Save the new time"}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>Keep the time</button>
      </div>
    </form>
  );
}

export function CancelVisitForm({ visit, busy, saving, onCancel, onClose }) {
  const [reason, setReason] = useState("");
  const submit = async (event) => {
    event.preventDefault();
    if (await onCancel({ reason: reason.trim() || null, expected_revision: visit.revision })) onClose();
  };
  return (
    <form className="mt-3 max-w-xl space-y-3" onSubmit={submit} data-testid={`cancel-form-${visit.id}`}>
      <label className={LABEL}>Reason (optional, only you see this)
        <input className={FIELD} maxLength={MAX_WORDS} value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>
      <div className="flex gap-2 flex-wrap">
        <button type="submit" className="btn-secondary" disabled={busy} data-testid={`cancel-save-${visit.id}`}>{saving ? "Saving..." : "Cancel the visit"}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>Keep the visit</button>
      </div>
    </form>
  );
}

const resultForm = (latest) => ({
  outcome: latest?.outcome || "completed", performed_on: latest?.performed_on || "", service_performed: latest?.service_performed || "",
  notes: latest?.notes || "", remaining_work: latest?.remaining_work || "", follow_up_due: latest?.follow_up_due || "",
});
const words = (value) => value.trim() || null;
const resultFacts = (form) => ({
  outcome: form.outcome, performed_on: form.performed_on || null, follow_up_due: form.follow_up_due || null,
  service_performed: words(form.service_performed), notes: words(form.notes), remaining_work: words(form.remaining_work),
});

// One horse's result on a visit, or a correction to it. A correction is a new version that names the one it
// corrects; the earlier one is kept (core.provider_visits.record_result).
export function ResultForm({ visit, horseId, horseName, latest, busy, saving, onSave, onClose }) {
  const [form, setForm] = useState(() => resultForm(latest));
  const attempt = useRef(null);
  const set = (key) => (event) => setForm((before) => ({ ...before, [key]: event.target.value }));
  const unresolved = form.outcome !== "completed";
  const problem = dateProblem(form.performed_on) || dateProblem(form.follow_up_due);
  const changed = !latest || JSON.stringify(resultFacts(form)) !== JSON.stringify(resultFacts(resultForm(latest)));   // a stray space is not a correction
  const ready = changed && !problem && (!unresolved || form.remaining_work.trim());

  const submit = async (event) => {
    event.preventDefault();
    if (!ready) return;
    const body = { horse_id: horseId, ...resultFacts(form), corrects_version: latest ? latest.version : null };
    const key = JSON.stringify(body);
    if (attempt.current?.key !== key) attempt.current = { key, id: newOperationId() };
    if (await onSave({ ...body, operation_id: attempt.current.id, expected_revision: visit.revision })) onClose();
  };

  return (
    <form className="mt-3 max-w-xl space-y-3" onSubmit={submit} data-testid={`result-form-${visit.id}-${horseId}`}>
      <p className="text-[13px] text-equine-ink break-words">{latest ? "Correct the result for" : "Result for"} {horseName}</p>
      <label className={LABEL}>Outcome
        <select className={FIELD} value={form.outcome} onChange={set("outcome")} data-testid="result-outcome">
          {Object.entries(OUTCOME_LABEL).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label className={LABEL}>Date of the work (optional)
        <input type="date" className={FIELD} value={form.performed_on} onChange={set("performed_on")} data-testid="result-performed-on" />
      </label>
      <label className={LABEL}>What was done (optional)
        <input className={FIELD} maxLength={MAX_WORDS} value={form.service_performed} onChange={set("service_performed")} data-testid="result-service" />
      </label>
      <label className={LABEL}>{unresolved ? "What still needs doing" : "Anything still to do (optional)"}
        <textarea className={FIELD} rows={2} maxLength={2000} value={form.remaining_work} onChange={set("remaining_work")} data-testid="result-remaining" />
      </label>
      <label className={LABEL}>Notes (optional)
        <textarea className={FIELD} rows={3} maxLength={4000} value={form.notes} onChange={set("notes")} data-testid="result-notes" />
      </label>
      <label className={LABEL}>Follow up by (optional)
        <input type="date" className={FIELD} value={form.follow_up_due} onChange={set("follow_up_due")} data-testid="result-follow-up" />
      </label>
      <div className="space-y-1 text-[12.5px] text-equine-inkMuted" data-testid="result-who-reads">
        <p>The horse's owner can read what was done, what's still to do and your notes. So can an active leasee, for a visit at the horse's current barn. Barn staff can see the outcome and dates, but not those words unless the owner shares them.</p>
        {latest && <p>The earlier result is kept, and the owner can still read it.</p>}
        {!visit.results?.length && <p>Once a result is saved, this visit's time can't be changed and it can't be cancelled.</p>}
        {form.outcome === "completed" && <p>A completed result can go into the horse's care history, with its date and follow-up.</p>}
        {latest?.outcome === "completed" && form.outcome !== "completed" && <p>Changing this from Completed can take it out of the horse's care history.</p>}
      </div>
      {problem && <p className="text-[12.5px] text-equine-clay" role="status">{problem}</p>}
      <div className="flex gap-2 flex-wrap">
        <button type="submit" className="btn-secondary" disabled={busy || !ready} data-testid="result-save">{saving ? "Saving..." : "Save the result"}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>Close</button>
      </div>
    </form>
  );
}
