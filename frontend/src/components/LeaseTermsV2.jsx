// FF-07-R002 slice B: each lease's own rights, requirements and owner notices (founder, 3 Nov 2026).
// The owner (or a trainer brokering the lease, or barn management) drafts them while the lease awaits its
// agreement; the owner approves the exact version; the lessee accepts by signing. The backend checks every field
// (core/lease_terms.py); this form only collects them.
import React, { useState } from "react";

const RIDING_LABELS = { none: "No riding", unlimited: "Rides whenever they choose", per_week: "A number of rides in any 7 days" };
const OTHER_RIDER_LABELS = { owner: "The owner", barn_trainer: "The barn's trainer", lesson_students: "Lesson students" };
const COST_LABELS = { board: "Board", care: "Care (vet, farrier, etc.)", training: "Training" };
const TRAINING_LABELS = { half: "Half training", full: "Full training" };
const OFF_PROPERTY_LABELS = { allowed: "Allowed", approval: "Needs the owner's approval", not_allowed: "Not allowed" };
const PRO_LABELS = { trainer: "Trainer", vet: "Vet", farrier: "Farrier" };

const dollars = (cents) => (cents ? (cents / 100).toFixed(2) : "");
const cents = (value) => {
  const n = Math.round(parseFloat(String(value || "").replace(/[$,]/g, "")) * 100);
  return Number.isFinite(n) && n > 0 ? n : null;
};
const wholeOrNull = (value) => {
  const n = parseInt(value, 10);
  return Number.isFinite(n) ? n : null;
};

export const EMPTY_TERMS_V2 = {
  rights: { riding: { mode: "none", rides_per_week: null, independent: true }, lessons: false, compete_and_haul: false,
    visit_at_will: false, other_riders: { owner: false, barn_trainer: false, lesson_students: false, named_user_ids: [] },
    no_sublease: true },
  requirements: { costs: { full_care: false, categories: [] }, lease_fee: null, training_minimum: null,
    ride_notice_hours: null, rider_restrictions: [], exercise_minimum_per_week: null, incident_reporting_hours: null,
    off_property: null, deposit: null, equipment: null, ending: null,
    own_professionals: { trainer: false, vet: false, farrier: false }, custom: [] },
  note: null,
};

// The stored terms (with stamps) back to what the API takes.
export const termsV2Body = (t) => {
  const { recorded_at, recorded_by_user_id, ...rest } = t || {};
  return rest;
};

export function LeaseTermsV2Summary({ terms, className = "" }) {
  if (!terms) return null;
  const r = terms.rights || {};
  const q = terms.requirements || {};
  const riding = r.riding || {};
  const others = Object.entries(r.other_riders || {}).filter(([k, v]) => v === true && OTHER_RIDER_LABELS[k]).map(([k]) => OTHER_RIDER_LABELS[k]);
  const named = (r.other_riders?.named_user_ids || []).length;
  if (named) others.push(`${named} named ${named === 1 ? "person" : "people"}`);
  const rights = [
    riding.mode === "per_week" ? `${riding.rides_per_week} rides in any 7 days${riding.independent === false ? "" : ", independently"}` : RIDING_LABELS[riding.mode],
    r.lessons && "use in lessons", r.compete_and_haul && "compete and haul", r.visit_at_will && "visit at will",
    r.care_requests === true && "send care requests to the barn (the owner is told of each)",
    others.length ? `also ridden by: ${others.join(", ")}` : "no one else rides",
    r.no_sublease !== false && "no sub-leasing",
  ].filter(Boolean);
  const costs = q.costs?.full_care ? "Full care (pays every cost)" : (q.costs?.categories || []).length
    ? `Pays: ${(q.costs.categories || []).map((c) => COST_LABELS[c] || c).join(", ")}` : "Pays no costs of the horse";
  const needs = [
    costs,
    q.lease_fee && `Lease fee $${dollars(q.lease_fee.amount_cents)} a month`,
    q.training_minimum && `At least ${TRAINING_LABELS[q.training_minimum.level] || q.training_minimum.level}${q.training_minimum.trainer_confirms ? " (trainer confirms sessions to the owner)" : ""}`,
    q.ride_notice_hours && `${q.ride_notice_hours} hours' notice before riding`,
    q.exercise_minimum_per_week && `Ridden or worked at least ${q.exercise_minimum_per_week} times in any 7 days`,
    q.incident_reporting_hours && `Incidents reported within ${q.incident_reporting_hours} hours`,
    q.off_property && `Off the property: ${OFF_PROPERTY_LABELS[q.off_property]}`,
    q.deposit && `Deposit $${dollars(q.deposit.amount_cents)}${q.deposit.return_conditions ? ` (${q.deposit.return_conditions})` : ""}`,
    q.equipment && `Equipment: ${q.equipment}`,
    q.ending && [q.ending.notice_days != null && `${q.ending.notice_days} days' notice to end`, q.ending.trial_days != null && `${q.ending.trial_days}-day trial`, q.ending.return_condition].filter(Boolean).join(", "),
    ...Object.entries(q.own_professionals || {}).filter(([, v]) => v).map(([k]) => `May bring their own ${PRO_LABELS[k]?.toLowerCase() || k}`),
    ...(q.rider_restrictions || []),
    ...(q.custom || []).map((c) => (c.text ? `${c.label}: ${c.text}` : c.label)),
  ].filter(Boolean);
  return (
    <div className={className} data-testid="lease-terms-v2-summary">
      <div><span className="font-medium">Rights:</span> {rights.join(" · ")}</div>
      <div><span className="font-medium">Requirements:</span> {needs.join(" · ")}</div>
      {terms.note && <div>{terms.note}</div>}
    </div>
  );
}

export function LeaseTermsV2Editor({ initial, isOwner, disclosureAgreed, disclosureWording, standingNotices = [],
  busy, onSave, onCancel, inputClass = "", buttonClass = "", careRequestsOffered = false }) {
  const base = initial ? termsV2Body(initial) : EMPTY_TERMS_V2;
  const [t, setT] = useState(JSON.parse(JSON.stringify({ ...EMPTY_TERMS_V2, ...base,
    rights: { ...EMPTY_TERMS_V2.rights, ...(base.rights || {}) },
    requirements: { ...EMPTY_TERMS_V2.requirements, ...(base.requirements || {}) } })));
  const [agree, setAgree] = useState(Boolean(disclosureAgreed));
  const [restrictions, setRestrictions] = useState((t.requirements.rider_restrictions || []).join("\n"));
  // The fee is typed as text and turned into cents when saved, so the box never reformats what is being typed.
  const [feeText, setFeeText] = useState(dollars(t.requirements.lease_fee?.amount_cents));
  const setRights = (patch) => setT((cur) => ({ ...cur, rights: { ...cur.rights, ...patch } }));
  const setNeeds = (patch) => setT((cur) => ({ ...cur, requirements: { ...cur.requirements, ...patch } }));
  const r = t.rights;
  const q = t.requirements;
  const toggle = (list, value) => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);

  const submit = () => {
    const body = JSON.parse(JSON.stringify(t));
    body.requirements.rider_restrictions = restrictions.split("\n").map((s) => s.trim()).filter(Boolean);
    body.requirements.custom = (body.requirements.custom || []).filter((c) => (c.label || "").trim());
    const fee = cents(feeText);
    body.requirements.lease_fee = fee ? { amount_cents: fee, interval: "month" } : null;
    if (body.rights.riding.mode !== "per_week") body.rights.riding.rides_per_week = null;
    if (!careRequestsOffered) delete body.rights.care_requests;   // C70: sent only while the server offers it
    // The owner's show-organizer agreement is sent only when competing is granted (the box is shown).
    onSave({ terms: body, ...(isOwner && body.rights.compete_and_haul ? { agree_show_disclosure: agree } : {}) });
  };

  const check = (label, checked, onChange, testid) => (
    <label className="inline-flex items-center gap-2 mr-4">
      <input type="checkbox" checked={Boolean(checked)} disabled={busy} onChange={(e) => onChange(e.target.checked)} data-testid={testid} />
      {label}
    </label>
  );
  const num = (label, value, onChange, testid, props = {}) => (
    <label className="block">
      <span className="text-[12px]">{label}</span>
      <input type="number" min={props.min ?? 1} max={props.max} value={value ?? ""} disabled={busy}
        onChange={(e) => onChange(wholeOrNull(e.target.value))} className={inputClass} data-testid={testid} />
    </label>
  );

  return (
    <div className="space-y-4 text-[13px]" data-testid="lease-terms-v2-editor">
      <fieldset className="space-y-2">
        <legend className="label-eyebrow">What the lessee may do</legend>
        <label className="block">
          <span className="text-[12px]">Riding</span>
          <select value={r.riding.mode} disabled={busy} className={inputClass} data-testid="terms-riding-mode"
            onChange={(e) => setRights({ riding: { ...r.riding, mode: e.target.value,
              rides_per_week: e.target.value === "per_week" ? (r.riding.rides_per_week || 1) : null } })}>
            {Object.entries(RIDING_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        {r.riding.mode === "per_week" && num("Rides in any 7 days", r.riding.rides_per_week,
          (n) => setRights({ riding: { ...r.riding, rides_per_week: n } }), "terms-rides-per-week", { max: 14 })}
        {r.riding.mode !== "none" && check("Rides independently (without an instructor)", r.riding.independent,
          (v) => setRights({ riding: { ...r.riding, independent: v } }), "terms-independent")}
        <div>
          {check("Use in lessons", r.lessons, (v) => setRights({ lessons: v }), "terms-lessons")}
          {check("Compete and haul", r.compete_and_haul, (v) => setRights({ compete_and_haul: v }), "terms-compete")}
          {check("Visit at will", r.visit_at_will, (v) => setRights({ visit_at_will: v }), "terms-visit")}
          {careRequestsOffered && check("Send care requests to the barn (the owner is told of each)", r.care_requests,
            (v) => setRights({ care_requests: v }), "terms-care-requests")}
          {check("No sub-leasing", r.no_sublease, (v) => setRights({ no_sublease: v }), "terms-no-sublease")}
        </div>
        <div>
          <span className="text-[12px] block">Who else may ride while the lease runs</span>
          {Object.entries(OTHER_RIDER_LABELS).map(([k, l]) => check(l, r.other_riders[k],
            (v) => setRights({ other_riders: { ...r.other_riders, [k]: v } }), `terms-other-${k}`))}
        </div>
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="label-eyebrow">What the lessee takes on</legend>
        <div>
          {check("Full care (pays every cost of the horse)", q.costs.full_care,
            (v) => setNeeds({ costs: { ...q.costs, full_care: v } }), "terms-full-care")}
          {!q.costs.full_care && Object.entries(COST_LABELS).map(([k, l]) => check(`Pays ${l.toLowerCase()}`,
            q.costs.categories.includes(k), () => setNeeds({ costs: { ...q.costs, categories: toggle(q.costs.categories, k) } }), `terms-cost-${k}`))}
        </div>
        <label className="block">
          <span className="text-[12px]">Monthly lease fee to the owner ($, optional)</span>
          <input value={feeText} inputMode="decimal" disabled={busy} className={inputClass} data-testid="terms-lease-fee"
            onChange={(e) => setFeeText(e.target.value)} />
        </label>
        <label className="block">
          <span className="text-[12px]">Minimum training</span>
          <select value={q.training_minimum?.level || ""} disabled={busy} className={inputClass} data-testid="terms-training-level"
            onChange={(e) => setNeeds({ training_minimum: e.target.value ? { level: e.target.value, trainer_confirms: Boolean(q.training_minimum?.trainer_confirms) } : null })}>
            <option value="">None</option>
            {Object.entries(TRAINING_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        {q.training_minimum && check("The trainer confirms training sessions to the owner", q.training_minimum.trainer_confirms,
          (v) => setNeeds({ training_minimum: { ...q.training_minimum, trainer_confirms: v } }), "terms-trainer-confirms")}
        {num("Hours' notice to the owner before riding (optional)", q.ride_notice_hours, (n) => setNeeds({ ride_notice_hours: n }), "terms-ride-notice", { max: 168 })}
        {num("Ridden or worked at least this many times in any 7 days (optional)", q.exercise_minimum_per_week, (n) => setNeeds({ exercise_minimum_per_week: n }), "terms-exercise", { max: 14 })}
        {num("Report injuries or illness to the owner within hours (optional)", q.incident_reporting_hours, (n) => setNeeds({ incident_reporting_hours: n }), "terms-incident", { max: 168 })}
        <label className="block">
          <span className="text-[12px]">Taking the horse off the property</span>
          <select value={q.off_property || ""} disabled={busy} className={inputClass} data-testid="terms-off-property"
            onChange={(e) => setNeeds({ off_property: e.target.value || null })}>
            <option value="">Not stated</option>
            {Object.entries(OFF_PROPERTY_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label className="block">
          <span className="text-[12px]">Rider restrictions (one per line)</span>
          <textarea value={restrictions} disabled={busy} rows={2} className={inputClass} data-testid="terms-restrictions"
            onChange={(e) => setRestrictions(e.target.value)} />
        </label>
        <div>
          <span className="text-[12px] block">The lessee may bring their own</span>
          {Object.entries(PRO_LABELS).map(([k, l]) => check(l, q.own_professionals[k],
            (v) => setNeeds({ own_professionals: { ...q.own_professionals, [k]: v } }), `terms-pro-${k}`))}
        </div>
        <div>
          <span className="text-[12px] block">Other requirements</span>
          {(q.custom || []).map((item, i) => (
            <div key={i} className="flex gap-2 mb-1">
              <input value={item.label} placeholder="Requirement" aria-label={`Requirement ${i + 1}`} maxLength={80} disabled={busy}
                className={inputClass} data-testid={`terms-custom-label-${i}`}
                onChange={(e) => setNeeds({ custom: q.custom.map((c, j) => (j === i ? { ...c, label: e.target.value } : c)) })} />
              <input value={item.text || ""} placeholder="Details" aria-label={`Requirement ${i + 1} details`} maxLength={500}
                disabled={busy} className={inputClass}
                onChange={(e) => setNeeds({ custom: q.custom.map((c, j) => (j === i ? { ...c, text: e.target.value } : c)) })} />
              <button type="button" className="underline text-[11px]" disabled={busy} aria-label={`Remove requirement ${i + 1}`}
                onClick={() => setNeeds({ custom: q.custom.filter((_, j) => j !== i) })}>remove</button>
            </div>
          ))}
          <button type="button" className="underline text-[12px]" disabled={busy || (q.custom || []).length >= 20} data-testid="terms-custom-add"
            onClick={() => setNeeds({ custom: [...(q.custom || []), { label: "", text: "" }] })}>Add a requirement</button>
        </div>
      </fieldset>

      <div className="text-[12px]" data-testid="terms-standing-notices">
        {standingNotices.map((n) => <div key={n}>{n}</div>)}
      </div>
      {isOwner && r.compete_and_haul && (
        <label className="flex items-start gap-2 text-[12px]" data-testid="terms-disclosure">
          <input type="checkbox" checked={agree} disabled={busy} onChange={(e) => setAgree(e.target.checked)} data-testid="terms-disclosure-agree" />
          <span>I agree: {disclosureWording}</span>
        </label>
      )}
      <div className="flex gap-2">
        <button type="button" disabled={busy} onClick={submit} className={buttonClass} data-testid="terms-v2-save">Save lease terms</button>
        <button type="button" disabled={busy} onClick={onCancel} className={buttonClass}>Cancel</button>
      </div>
    </div>
  );
}
