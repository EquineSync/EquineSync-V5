import { canSeeAdminSection } from "./permissions";

// Historical names are disclosure-only entries. Neither has an implemented
// assistant package; unrelated AI flags must never activate either entry.
export const ASSISTANT_AVAILABILITY = Object.freeze({
  founder_executive: Object.freeze({
    name: "Founder Executive",
    available: false,
    reason: "not_implemented",
    retrieval: false,
    autonomousActions: false,
    explanation: "This assistant is unavailable. Review the existing platform reports yourself. It cannot search across accounts or take actions.",
  }),
  horse_intelligence: Object.freeze({
    name: "Horse Intelligence",
    available: false,
    reason: "not_implemented",
    retrieval: false,
    autonomousActions: false,
    explanation: "This assistant is unavailable. Review this horse’s existing care records yourself. It cannot retrieve additional records, give a clinical assessment, or take actions.",
  }),
});

// Mirrors App's existing horseDirectory entry gate. The page must also have
// loaded the requested horse through its current authorized context before
// supplying horseId. This does not grant record or Care Ledger access.
const HORSE_PROFILE_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];

export function contextualAssistant({ lane, user, horseId }) {
  if (!user?.id) return null;
  if (!Object.prototype.hasOwnProperty.call(ASSISTANT_AVAILABILITY, lane)) return null;
  const entry = ASSISTANT_AVAILABILITY[lane];
  if (lane === "founder_executive") {
    if (!canSeeAdminSection(user, "dashboard") || !canSeeAdminSection(user, "reports")) return null;
    return { ...entry, manualPath: "/admin/portal/reports", manualLabel: "Review platform reports" };
  }
  if (!HORSE_PROFILE_ROLES.includes(user.role) || typeof horseId !== "string" || !horseId.trim()) return null;
  return { ...entry, manualPath: `/horses/${encodeURIComponent(horseId)}?tab=care`, manualLabel: "Review this horse’s Care Ledger" };
}
