export const categories = { riding: "Riding", care: "Care", grooming: "Grooming", tack_management: "Tack management" };
const text = value => typeof value === "string" && value.length > 0;
const number = value => Number.isSafeInteger(value) && value > 0;
const named = item => text(item?.id) && text(item.name);
function definition(item) {
  return text(item?.name) && text(item.discipline) && (item.details == null || typeof item.details === "string") &&
    Array.isArray(item.levels) && item.levels.length > 0 && item.levels.every(l => named(l) &&
      Array.isArray(l.steps) && l.steps.length > 0 && l.steps.every(s => named(s) && Object.hasOwn(categories, s.category)));
}
export const pickPrograms = data => Array.isArray(data?.programs) && data.programs.every(p =>
  text(p?.program_id) && number(p.revision) && definition(p.definition)) ? data.programs : null;
export const pickCatalog = data => pickPrograms(data) && Array.isArray(data.starters) && data.starters.every(s =>
  named(s) && number(s.version)) ? data : null;

const attributed = event => text(event?.at) && text(event.trainer_name);
function enrollment(row) {
  return text(row?.id) && number(row.version) && number(row.revision) && text(row.trainer_name) && definition(row.definition) &&
    row.definition.levels.some(l => l.id === row.level_id) && Array.isArray(row.marks) &&
    row.marks.every(m => text(m?.step_id) && attributed(m)) && Array.isArray(row.events) &&
    row.events.every(e => attributed(e) && ["enrolled", "advanced", "ended", "marked"].includes(e.kind));
}
export const pickProgress = data => typeof data?.can_manage === "boolean" && (data.current === null || enrollment(data.current)) ? data : null;
export const pickHistory = row => enrollment(row) && text(row.ended_at) ? row : null;
