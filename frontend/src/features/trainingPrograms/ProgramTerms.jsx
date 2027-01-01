import React from "react";
import { CADENCES, DAYS } from "../../lib/trainingPrograms";

const DAY = Object.fromEntries(DAYS);
const CADENCE = Object.fromEntries(CADENCES);

// A program's terms as the owner side reads them (components/TrainingEnrollmentsPanel.jsx Terms), so the trainer
// writes what the owner will be shown.
export function ProgramTerms({ terms, testId }) {
  const commitment = terms?.commitment || {};
  const days = (commitment.days || []).map((d) => DAY[d] || d).join(", ");
  return (
    <dl className="mt-2 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-sm" data-testid={testId}>
      {terms?.discipline && <><dt className="text-equine-inkMuted">Discipline</dt><dd>{terms.discipline}</dd></>}
      <dt className="text-equine-inkMuted">Sessions</dt>
      <dd>{commitment.sessions_per_week} a week{days ? ` · ${days}` : ""}</dd>
      <dt className="text-equine-inkMuted">Updates</dt><dd>{CADENCE[terms?.update_cadence] || terms?.update_cadence}</dd>
      <dt className="text-equine-inkMuted">Missed sessions</dt><dd>{terms?.exception_policy}</dd>
    </dl>
  );
}

const FIELD = "rounded border border-equine-hairline p-2";

// The terms a program is written with. `locked` holds them as sent while an answer is unclear.
export function TermsFields({ form, onChange, locked, trainers, trainer, onTrainer }) {
  const set = (key) => (event) => onChange({ ...form, [key]: event.target.value });
  const toggle = (day) => onChange({ ...form, days: form.days.includes(day) ? form.days.filter((d) => d !== day) : [...form.days, day] });
  return (
    <fieldset disabled={locked} className="grid gap-3 min-w-0" data-testid="training-program-fields">
      {trainers && (
        <label className="grid gap-1">Trainer
          <select className={FIELD} value={trainer} onChange={(event) => onTrainer(event.target.value)}>
            <option value="">Choose a trainer</option>
            {trainers.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
        </label>
      )}
      <label className="grid gap-1">Program name
        <input className={FIELD} value={form.name} maxLength={120} onChange={set("name")} />
      </label>
      <label className="grid gap-1">Discipline (optional)
        <input className={FIELD} value={form.discipline} maxLength={80} onChange={set("discipline")} />
      </label>
      <label className="grid gap-1">Sessions a week
        <input className={FIELD} type="number" min={1} max={14} step={1} value={form.sessions} onChange={set("sessions")} />
      </label>
      <fieldset className="grid gap-1">
        <legend>Days (optional)</legend>
        <div className="flex flex-wrap gap-3">
          {DAYS.map(([day, label]) => (
            <label key={day} className="inline-flex items-center gap-1">
              <input type="checkbox" checked={form.days.includes(day)} onChange={() => toggle(day)} />{label}
            </label>
          ))}
        </div>
      </fieldset>
      <label className="grid gap-1">Written updates
        <select className={FIELD} value={form.cadence} onChange={set("cadence")}>
          <option value="">Choose how often</option>
          {CADENCES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label className="grid gap-1">When a session is missed or cancelled
        <textarea className={FIELD} rows={3} value={form.policy} maxLength={2000} onChange={set("policy")} />
      </label>
    </fieldset>
  );
}
