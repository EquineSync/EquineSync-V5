// #1588: the owner's emergency procedure approvals on the Authorization Record (backend/core/emergency_procedures.py).
// Offered while CARE_EMERGENCY_PROCEDURES_ENABLED is on (the read says procedures_offered); what is already stored shows
// whatever the switch says, to everyone who reads the record. Where the emergency care clause has a word, these use it:
// the barn's owner, manager and trainers, and the alternate contact.
import React from "react";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[15px]";

export const APPROVER_ROLES = [["owner", "Barn Owner"], ["manager", "Barn Manager"], ["trainers", "Trainers"]];
const ROLE_WORDS = { owner: "owner", manager: "manager", trainers: "trainers" };
export const SURGERY = [["allowed", "Allowed"], ["not_allowed", "Not Allowed"], ["after_reaching_owner", "Only After Reaching the Owner"]];
export const EUTHANASIA = [["permitted", "Permitted"], ["not_permitted", "Not Permitted"]];
export const PROCEDURE_KEYS = ["approvers", "surgery_or_referral", "referral_hospital", "transport", "insurance",
  "alternate_contact", "euthanasia_if_unreachable", "drug_reactions", "euthanasia_wait_minutes", "aftercare_plan",
  "other_instructions"];
export const WAIT_LIMIT = 240;   // minutes, as backend/core/emergency_procedures.WAIT_LIMIT
const PARTS = {
  referral_hospital: [["name", "Name"], ["phone", "Phone"]],
  insurance: [["insurer", "Insurer"], ["policy_number", "Policy Number"], ["emergency_phone", "Emergency Line"]],
  alternate_contact: [["name", "Name"], ["phone", "Phone"], ["relationship", "Relationship"]],
};

const either = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} or ${words[words.length - 1]}`);

// Who may approve, for a record that authorizes treatment: the roles the owner named, or, for a record saved before
// the roles, the clause's default.
export const approversLine = (a) => {
  if (!a?.set || !a.authorized) return null;
  if (!Array.isArray(a.approvers) || !a.approvers.length) return "Roles not named: the clause's default applies.";
  const words = APPROVER_ROLES.filter(([r]) => a.approvers.includes(r)).map(([r]) => ROLE_WORDS[r]);
  return `The barn's ${either(words)} may approve up to ${a.currency || "USD"} ${Number(a.max_amount || 0).toLocaleString()}.`;
};

const partsLine = (value, field) => PARTS[field].map(([k]) => value?.[k]).filter(Boolean).join(" · ");
const amount = (a) => (a?.authorized && a.max_amount ? ` of ${a.currency || "USD"} ${Number(a.max_amount).toLocaleString()}` : "");

// The lead's review of #2215, point 2: each answer says when it applies, in the clause's own words (paragraph 4,
// backend/core/emergency_care_clause.py), and promises nothing beyond it. Read alone, "Permitted" could be taken as a
// wider permission than the record gives.
export const surgeryLine = (a) => ({
  allowed: `Allowed, up to the approval limit${amount(a)}.`,
  not_allowed: "Not allowed without the owner's consent.",
  after_reaching_owner: "Only after reaching the owner.",
}[a?.surgery_or_referral] || null);

const unreachable = (a) => (a?.alternate_contact?.name
  ? "neither the owner nor the alternate contact can be reached after reasonable efforts"
  : "the owner can't be reached after reasonable efforts");
// The lead's 8022975030 on #1588: the owner's wait only ever adds a condition, and only to "Permitted".
export const waitWords = (minutes) => {
  const unit = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  return [hours ? unit(hours, "hour") : null, rest ? unit(rest, "minute") : null].filter(Boolean).join(" ");
};
const waitCondition = (a) => {
  const minutes = Number(a?.euthanasia_wait_minutes) || 0;
  if (minutes <= 0) return ".";
  const reached = a?.alternate_contact?.name ? "the owner or the alternate contact is" : "the owner is";
  return `, and no sooner than ${waitWords(minutes)} after the first attempt to reach the owner. If ${reached} reached `
    + "during the wait, they decide. The wait applies only to euthanasia; other emergency care can go ahead.";
};
export const euthanasiaLine = (a) => ({
  permitted: "Permitted only if the attending veterinarian determines in writing that it is necessary to end severe "
    + `suffering, and ${unreachable(a)}${waitCondition(a)}`,
  not_permitted: "Not permitted without the owner's consent.",
}[a?.euthanasia_if_unreachable] || null);

// The stored items, as staff and the owner read them: on the card, and on the incident page (IncidentDetail), which
// gives its own test id and spacing. Nothing renders when there is nothing to show.
export function ProceduresView({ data, testid = "emergency-authorization-procedures", className = "mt-2" }) {
  if (!data?.set) return null;
  const who = approversLine(data);
  const rows = [
    ["surgery", "Surgery or Referral", surgeryLine(data)],
    ["hospital", "Referral Hospital", data.referral_hospital && partsLine(data.referral_hospital, "referral_hospital")],
    ["transport", "Transport", data.transport],
    ["insurance", "Insurance", data.insurance && partsLine(data.insurance, "insurance")],
    ["alternate", "Alternate Contact", data.alternate_contact && partsLine(data.alternate_contact, "alternate_contact")],
    ["euthanasia", "Humane Euthanasia", euthanasiaLine(data)],
    // Shown whenever stored, whatever the choice: an after-care plan matters however a horse dies.
    ["aftercare", "After-Care Plan", data.aftercare_plan],
    ["other", "Other Instructions", data.other_instructions],
    ["reactions", "Drug Reactions", data.drug_reactions],
  ].filter(([, , text]) => text);
  if (!who && !rows.length) return null;
  return (
    <div className={className} data-testid={testid}>
      {who && <div className="text-equine-ivory" data-testid="emergency-authorization-approvers">{who}</div>}
      {rows.map(([id, title, text]) => (
        <div key={id} className="text-equine-inkMuted mt-1" data-testid={`emergency-authorization-procedure-${id}`}>
          <span className="label-eyebrow mr-1">{title}:</span>{text}
        </div>
      ))}
    </div>
  );
}

// The form's starting values for the items, from the read.
export const procedureForm = (data) => ({
  approvers: Array.isArray(data?.approvers) ? [...data.approvers] : [],
  surgery_or_referral: data?.surgery_or_referral || "",
  euthanasia_if_unreachable: data?.euthanasia_if_unreachable || "",
  transport: data?.transport || "",
  drug_reactions: data?.drug_reactions || "",
  euthanasia_wait_minutes: data?.euthanasia_wait_minutes ? String(data.euthanasia_wait_minutes) : "",
  aftercare_plan: data?.aftercare_plan || "",
  other_instructions: data?.other_instructions || "",
  ...Object.fromEntries(Object.entries(PARTS).map(([field, parts]) => [field,
    Object.fromEntries(parts.map(([k]) => [k, data?.[field]?.[k] || ""]))])),
});

// What a save sends: while the items are offered, every item the form holds (an empty one clears it); otherwise none, a
// restored draft's included. The server keeps an item not sent as stored.
export const withProcedures = (form, offered) => ({
  ...Object.fromEntries(Object.entries(form).filter(([k]) => !PROCEDURE_KEYS.includes(k))),
  ...(offered ? Object.fromEntries(PROCEDURE_KEYS.filter((k) => form[k] !== undefined).map((k) => [k, form[k]])) : {}),
});

export function ProceduresFields({ form, setForm, disabled }) {
  const roles = form.approvers || [];
  const toggle = (role) => setForm({ ...form, approvers: roles.includes(role) ? roles.filter((r) => r !== role) : [...roles, role] });
  const put = (field, k, value) => setForm({ ...form, [field]: { ...(form[field] || {}), [k]: value } });
  const select = (key, title, pairs, hint) => (
    <label className="block">
      <div className="label-eyebrow mb-1.5">{title}</div>
      <select disabled={disabled} value={form[key] || ""} onChange={(e) => setForm({ ...form, [key]: e.target.value })}
        data-testid={`emergency-authorization-${key}`} className={input}>
        <option value="">Not stated</option>
        {pairs.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      <div className="text-sm text-equine-inkMuted mt-1" data-testid={`emergency-authorization-${key}-hint`}>{hint}</div>
    </label>
  );
  const parts = (field, title) => (
    <fieldset className="md:col-span-2" data-testid={`emergency-authorization-${field}`}>
      <legend className="label-eyebrow mb-1">{title}</legend>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
        {PARTS[field].map(([k, l]) => (
          <input key={k} disabled={disabled} value={form[field]?.[k] || ""} onChange={(e) => put(field, k, e.target.value)}
            aria-label={`${title}: ${l}`} placeholder={l} data-testid={`emergency-authorization-${field}-${k}`}
            className={`${input} placeholder:text-equine-inkMuted`} />
        ))}
      </div>
    </fieldset>
  );
  return (
    <fieldset className="md:col-span-2 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="emergency-authorization-procedures-form">
      <legend className="font-semibold text-equine-ivory mb-1">Procedure Approvals</legend>
      <div className="md:col-span-2">
        <div className="label-eyebrow mb-1.5">Who May Approve Up to Your Amount</div>
        <div className="flex flex-wrap gap-4">
          {APPROVER_ROLES.map(([role, text]) => (
            <label key={role} className="flex items-center gap-2 text-[15px] text-equine-ivory">
              <input disabled={disabled} type="checkbox" checked={roles.includes(role)} onChange={() => toggle(role)}
                data-testid={`emergency-authorization-approver-${role}`} /> {text}
            </label>
          ))}
        </div>
        {form.authorized && !roles.length && (
          <div className="text-sm text-equine-inkMuted mt-1">Choose at least one before you save.</div>
        )}
      </div>
      {select("surgery_or_referral", "Surgery or Referral", SURGERY,
        "Allowed means up to your approval limit. Above it, or if not stated, staff need your consent.")}
      {select("euthanasia_if_unreachable", "Humane Euthanasia When You Can't Be Reached", EUTHANASIA,
        "Permitted only if the attending veterinarian determines in writing that it is necessary to end severe "
        + "suffering, and neither you nor your alternate contact, if you name one, can be reached. If not stated, it is not "
        + "permitted.")}
      {form.euthanasia_if_unreachable === "permitted" && (
        <label className="block">
          <div className="label-eyebrow mb-1.5">Wait Before Euthanasia (Minutes)</div>
          <input disabled={disabled} type="number" min={0} max={WAIT_LIMIT} step={1} inputMode="numeric"
            value={form.euthanasia_wait_minutes || ""} onChange={(e) => setForm({ ...form, euthanasia_wait_minutes: e.target.value })}
            data-testid="emergency-authorization-euthanasia_wait_minutes" className={input} />
          <div className="text-sm text-equine-inkMuted mt-1" data-testid="emergency-authorization-euthanasia_wait_minutes-hint">
            {`Euthanasia waits at least this long after the first attempt to reach you, even if no one can be reached sooner, and whoever is reached meanwhile decides. Leave it empty or 0 for no extra wait. At most ${WAIT_LIMIT} minutes.`}
          </div>
        </label>
      )}
      <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">After-Care Plan</div>
        <textarea disabled={disabled} rows={2} maxLength={1000} value={form.aftercare_plan || ""} onChange={(e) => setForm({ ...form, aftercare_plan: e.target.value })}
          placeholder="What should happen afterwards, and who to call" data-testid="emergency-authorization-aftercare_plan" className={input} /></label>
      <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Other Instructions</div>
        <textarea disabled={disabled} rows={2} maxLength={1000} value={form.other_instructions || ""} onChange={(e) => setForm({ ...form, other_instructions: e.target.value })}
          placeholder="Anything else you want the vet and staff to follow" data-testid="emergency-authorization-other_instructions" className={input} /></label>
      {parts("referral_hospital", "Referral Hospital")}
      <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Transport</div>
        <textarea disabled={disabled} rows={2} maxLength={300} value={form.transport || ""} onChange={(e) => setForm({ ...form, transport: e.target.value })}
          placeholder="Who may haul the horse, and how" data-testid="emergency-authorization-transport" className={input} /></label>
      {parts("insurance", "Insurance")}
      {parts("alternate_contact", "Alternate Contact")}
      <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Drug Reactions</div>
        <textarea disabled={disabled} rows={2} maxLength={1000} value={form.drug_reactions || ""} onChange={(e) => setForm({ ...form, drug_reactions: e.target.value })}
          placeholder="Known reactions to medicines" data-testid="emergency-authorization-drug_reactions" className={input} /></label>
    </fieldset>
  );
}
