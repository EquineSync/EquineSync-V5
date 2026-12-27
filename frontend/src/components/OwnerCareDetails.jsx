import React from "react";
import { fmtDate } from "../lib/api";
import { CorrectionHistory, CorrectionLabel, INJURY_FIELDS, REMOVED_LINE, VET_FIELDS, isRemoved } from "./ClinicalCorrection";
import { AskForCorrection } from "./ClinicalCorrectionRequests";

// FF-06-R008-A: a corrected entry shows its label and history (the reason, and who under 14d); one recorded on the
// wrong horse reads as removed, with none of its content (the server sends it so).
const CLINICAL_FIELDS = [...VET_FIELDS, ...INJURY_FIELDS];
const CLINICAL_STORES = { vet_records_recent: "vet_records", injuries_active: "injuries" };

// Only known care display fields are rendered. Receiving a larger record never
// turns arbitrary note, contact, billing, actor, or internal keys into UI fields.
const FIELDS = {
  identity: { name: "Name", barn_name: "Barn name", registered_name: "Registered name", show_name: "Show name", breed: "Breed", color: "Color", age: "Age", dob: "Birth date", sex: "Sex", height_hands: "Height (hands)", markings: "Markings", microchip_number: "Microchip", tattoo_number: "Tattoo", registry_numbers: "Registry numbers" },
  feeding: { grain_feed_type: "Feed", amount: "Amount", amount_value: "Amount", amount_unit: "Unit", schedule: "Schedule", prep_instructions: "Preparation instructions", soaking: "Soaking instructions", supplements: "Supplements", water_source: "Water source", water_check_required: "Water check required", special_handling_notes: "Handling instructions", horse_preferences: "Preferences", sensitivities: "Sensitivities" },
  hay_access: { access_type: "Access type", hay_type: "Hay type", quantity_per_feeding: "Per feeding", quantity_value: "Quantity", quantity_unit: "Unit", target_level: "Target level", source_location: "Storage location", allergy_restriction_notes: "Restrictions", slow_feeder_used: "Slow feeder", hay_nets: "Hay nets" },
  stall_bedding: { stall_number: "Stall", barn_aisle_section: "Barn / aisle", stall_type: "Housing type", bedding_type: "Bedding", bedding_type_other: "Other bedding", bedding_depth_preference: "Bedding depth", banked_bedding_required: "Banked bedding", dust_sensitivity: "Dust sensitivity", respiratory_restriction_notes: "Respiratory restrictions", bedding_allergy_notes: "Bedding allergies", spot_clean_frequency: "Spot cleaning", muck_schedule: "Mucking schedule", full_strip_schedule: "Full strip schedule", add_bedding_threshold: "Add bedding when", stall_safety_notes: "Stall safety", water_bucket_check_required: "Water bucket checks", automatic_waterer_present: "Automatic waterer" },
  turnout: { pasture_paddock_assignment: "Pasture or paddock", turnout_group: "Group", schedule: "Schedule", required_apparel: "Required gear", buddies: "Turnout companions", avoid: "Keep separate from", grass_restrictions: "Grass restrictions", mud_restrictions: "Mud restrictions", weather_rules: "Weather instructions", injury_risk_notes: "Safety precautions", catching_notes: "Catching instructions" },
  handling_behavior: { catching_notes: "Catching", grooming_sensitivities: "Grooming sensitivities", tacking_preferences: "Tacking", trailer_loading_notes: "Trailer loading", clipping_notes: "Clipping", injection_behavior: "Injections", farrier_behavior: "Farrier handling", vet_behavior: "Veterinary handling", known_risks: "Known risks" },
  riding_training: { discipline: "Discipline", current_level: "Level", goals_short_term: "Short-term goals", goals_long_term: "Long-term goals", weekly_work_plan: "Weekly work plan", ride_schedule: "Ride schedule", lesson_schedule: "Lesson schedule", exercise_restrictions: "Exercise restrictions", conditioning_plan: "Conditioning plan", competition_goals: "Competition goals" },
};
const TITLES = { identity: "Identity", feeding: "Feeding", hay_access: "Hay & access", stall_bedding: "Stall & bedding", turnout: "Turnout", handling_behavior: "Handling & behavior", riding_training: "Riding & training" };
const ITEM_FIELDS = { name: "Name", label: "Description", time: "Time", amount: "Amount", amount_value: "Amount", amount_unit: "Unit", quantity: "Quantity", unit: "Unit", duration: "Duration", paddock: "Paddock", type: "Type", schedule: "Schedule", instructions: "Instructions", category: "Category", storage_location: "Storage location", dosage: "Recorded dosage", frequency: "Frequency", route: "Route", title: "Title", date: "Date", status: "Status", score: "Score", summary: "Summary" };
const present = value => value != null && value !== "" && !(Array.isArray(value) && value.length === 0);
// 14d: who recorded a clinical entry, as they were then. The server sends it only to the owner side, behind the
// historical_attribution switch; a role this map doesn't know is left out rather than shown as a raw key.
const ROLE_LABELS = { admin: "Barn admin", barn_owner: "Barn owner", barn_manager: "Barn manager", trainer: "Trainer", groom: "Groom", working_student: "Working student", horse_owner: "Owner", parent: "Guardian", rider: "Rider", veterinarian: "Veterinarian", farrier: "Farrier", service_provider: "Provider" };
// Founder 14d: where nothing reliable was recorded, say so in these words rather than guess from today's staff. The
// server sends attribution null for such a row (and no attribution at all with the switch off: then nothing is said).
function RecordedBy({ by }) {
  const cls = "text-sm text-equine-inkMuted mt-1";
  if (!by || typeof by !== "object") return <p className={cls} data-testid="owner-care-recorded-by-unknown">Author not recorded</p>;
  const parts = [by.name || "Individual recorder unknown", ROLE_LABELS[by.role], by.org, by.recorded_at && fmtDate(by.recorded_at)].filter(Boolean);
  return <p className={cls} data-testid="owner-care-recorded-by">Recorded by: {parts.join(" · ")}</p>;
}
// FF-06-R008-B: ``collection`` names the store a list of clinical entries came from, so the owner side may ask for a
// correction of each (drawn only where the server says they may ask).
function Value({ value, collection }) {
  if (!present(value)) return <span>Not recorded</span>;
  // A clinical entry is keyed by its own id, so a refresh that reorders the list never hands one entry's open form to another.
  if (Array.isArray(value)) return <ul className="space-y-1">{value.map((item, index) => <li key={collection && item?.id ? `${collection}:${item.id}` : index}><Value value={item} collection={collection} /></li>)}</ul>;
  if (typeof value === "object") {
    if (isRemoved(value)) return <span data-testid="owner-care-removed">{REMOVED_LINE}</span>;
    const entries = Object.entries(ITEM_FIELDS).filter(([key]) => present(value[key]));
    const body = entries.length ? <dl className="space-y-1">{entries.map(([key, label]) => <div key={key} className="flex flex-wrap gap-x-2"><dt>{label}:</dt><dd><Value value={value[key]} /></dd></div>)}</dl> : <span>Details are recorded. Ask the barn to review the current instructions.</span>;
    const corrected = value.correction_state ? <div><CorrectionLabel row={value} /><CorrectionHistory row={value} fields={CLINICAL_FIELDS} /></div> : null;
    const ask = collection ? <AskForCorrection row={value} collection={collection} /> : null;
    if (Object.prototype.hasOwnProperty.call(value, "attribution")) return <div>{body}<RecordedBy by={value.attribution} />{corrected}{ask}</div>;
    return corrected || ask ? <div>{body}{corrected}{ask}</div> : body;
  }
  return <span>{typeof value === "boolean" ? value ? "Yes" : "No" : String(value)}</span>;
}
function Rows({ record, fields, collections }) {
  const entries = Object.entries(fields).filter(([key]) => present(record?.[key]));
  return entries.length ? <dl className="space-y-3">{entries.map(([key, label]) => <div key={key} className="grid gap-1 sm:grid-cols-[180px_1fr] text-sm"><dt className="text-equine-inkMuted">{label}</dt><dd className="min-w-0 break-words"><Value value={record[key]} collection={collections?.[key]} /></dd></div>)}</dl> : <p className="text-sm text-equine-inkMuted">No care details are available in this section.</p>;
}
function Section({ name, children, id }) {
  return <section id={id} className="rounded-lg border border-equine-hairline bg-equine-card p-5 space-y-3" data-testid={`owner-care-detail-${name}`}><h3 className="font-display text-2xl">{TITLES[name] || name}</h3>{children}</section>;
}
export function OwnerCareSection({ name, sections }) {
  if (!sections || typeof sections !== "object") return <p role="status">Care details are not available. Ask the barn to review the current instructions.</p>;
  // FF-06-R003: the history's vet entries open here (#care-health).
  if (name === "health") return <Section name="Health" id="care-health"><Rows record={sections.health} fields={{ medications: "Recorded medications", vet_records_recent: "Recent veterinary records", injuries_active: "Active injuries", wellness_latest: "Latest wellness record", allergies_legacy: "Allergies" }}
    collections={CLINICAL_STORES} /></Section>;
  if (!Object.prototype.hasOwnProperty.call(FIELDS, name)) return null;
  return <Section name={name}><Rows record={name === "identity" ? sections[name] : sections[name]?.structured} fields={FIELDS[name]} />
    {sections[name]?.legacy && <p className="text-sm text-equine-inkMuted">Earlier text instructions are recorded. Ask the barn to review the current plan.</p>}
  </Section>;
}
export default function OwnerCareDetails({ sections }) {
  if (!sections || typeof sections !== "object") return <p role="status">Care details are not available. Ask the barn to review the current instructions.</p>;
  return <section className="space-y-4" aria-labelledby="owner-care-details-title" data-testid="owner-care-details">
    <div><h2 id="owner-care-details-title" className="font-display text-3xl">Current Care Instructions</h2><p className="text-sm text-equine-inkMuted mt-1">Care completion is recorded separately. To request a change, use Ask the barn.</p></div>
    {Object.keys(FIELDS).map(name => <OwnerCareSection key={name} name={name} sections={sections} />)}
    <Section name="Equipment"><Value value={sections.equipment} /></Section>
    <OwnerCareSection name="health" sections={sections} />
  </section>;
}
