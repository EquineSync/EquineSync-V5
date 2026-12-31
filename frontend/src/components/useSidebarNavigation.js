import { useEstimateReviewLink } from "./EventEstimateReview";
import { getRoleNavigation } from "../lib/roleNavigation";
import { useArrivalsAvailable } from "../lib/arrivalsCapability";
import { GROUP_VISIT_MANAGEMENT_ROLES, GROUP_VISIT_OWNER_SIDE_ROLES, useGroupVisitsAvailable } from "../lib/groupVisitsCapability";
import { INSTRUCTION_REVIEW_STAFF_ROLES, useInstructionReviewsAvailable } from "../lib/instructionReviews";
import { HELP_HOME, STAFF_ROLES as CARE_HELP_STAFF_ROLES, useCareHelpAvailable } from "../lib/careHelp";
import { opensTrainingEvents, useTrainingEventCapabilities } from "../lib/trainingEventsCapability";
import { useRiderOwnsHorse, withRiderHorses } from "../lib/riderHorsesCapability";
import { useRiderAssessmentsAvailable } from "../lib/riderAssessmentsCapability";
import { canBrowseRiderDirectory } from "../lib/riderProfiles";
import { useRiderPracticeAvailable } from "../lib/riderPracticeCapability";
import { useMaintenanceCapabilities } from "../lib/maintenanceCapability";
import { useMessageViews } from "../lib/messageViews";
import { useServiceOpeningsAvailable } from "../lib/serviceRequestCapabilities";
import { activeBarn } from "../lib/api";

// FF-12: barn roles that work arrivals and departures. Shown only where the
// server says the feature is switched on.
const ARRIVAL_ROLES = ["admin", "barn_owner", "barn_manager", "groom", "working_student"];
export const ARRIVALS_ITEM = { to: "/horse-stays", label: "Arrivals & Departures", icon: "horse" };

export function withArrivals(sections, available) {
  if (!available || !sections.length) return sections;
  const at = Math.max(0, sections.findIndex((section) => section.label === "Operations"));
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, ARRIVALS_ITEM] } : section));
}

// FF-10: group provider visits, shown only where the server says they are switched on: management organises them
// (under Operations), the owner side signs its horses up (under My Horse or Guardian).
export const GROUP_VISITS_ITEM = { to: "/care/group-visits", label: "Professional Visits", icon: "horse" };
export const OWNER_GROUP_VISITS_ITEM = { to: "/owner/group-visits", label: "Professional Visits", icon: "horse" };

export function withGroupVisits(sections, available, role) {
  if (!available || !sections.length) return sections;
  const management = GROUP_VISIT_MANAGEMENT_ROLES.includes(role);
  if (!management && !GROUP_VISIT_OWNER_SIDE_ROLES.includes(role)) return sections;
  // The owner side's own section where the role has one; otherwise the role's first work section.
  const labels = management ? ["Operations"] : ["My Horse", "Guardian", "Rider", "Trainer", "Daily Work"];
  const found = labels.map((label) => sections.findIndex((section) => section.label === label)).find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  const item = management ? GROUP_VISITS_ITEM : OWNER_GROUP_VISITS_ITEM;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, item] } : section));
}

// FF-08-R005: changed care instructions to review, shown to barn staff only where the server says reviews are on.
export const INSTRUCTION_REVIEWS_ITEM = { to: "/care/instruction-reviews", label: "Changed Instructions", icon: "clipboard" };

export function withInstructionReviews(sections, available, role) {
  if (!available || !sections.length || !INSTRUCTION_REVIEW_STAFF_ROLES.includes(role)) return sections;
  const found = ["Daily Work", "Operations", "Trainer"].map((label) => sections.findIndex((section) => section.label === label))
    .find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, INSTRUCTION_REVIEWS_ITEM] } : section));
}

// FF-17: training events, shown only where the server says they are switched on, to the logins they are for and to a
// rider's guardian whatever their login (lib/trainingEventsCapability).
export const TRAINING_EVENTS_ITEM = { to: "/training-events", label: "Training Events", icon: "training" };
const TRAINING_EVENT_SECTIONS = ["Trainer", "Program", "Operations", "My Horse", "Guardian", "Rider"];

export function withTrainingEvents(sections, available) {
  if (!available || !sections.length) return sections;
  const found = TRAINING_EVENT_SECTIONS.map((label) => sections.findIndex((section) => section.label === label)).find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, TRAINING_EVENTS_ITEM] } : section));
}

// FF-16-R008: rider assessments, beside Training Sessions, shown only where the
// server's rubric answers: the switch is on and the person is the barn's trainers
// or management. Only their menus hold Training Sessions; staff do not see it
// (founder, 1 Nov).
export const RIDER_ASSESSMENTS_ITEM = { to: "/rider-assessments", label: "Rider Assessments", icon: "clipboard" };
const hasTrainingLog = (section) => section.items.some((item) => item.to === "/training");

export function withRiderAssessments(sections, available) {
  if (!available) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === RIDER_ASSESSMENTS_ITEM.to))) return sections;
  const at = sections.findIndex(hasTrainingLog);
  if (at < 0) return sections;
  return sections.map((section, i) => {
    if (i !== at) return section;
    const after = section.items.findIndex((item) => item.to === "/training") + 1;
    return { ...section, items: [...section.items.slice(0, after), RIDER_ASSESSMENTS_ITEM, ...section.items.slice(after)] };
  });
}

// FF-16-R002/R006: practice lists, beside Training Sessions, for the people who keep them (core/practice_assignments
// _require_author: management and trainers; barn owners read Training Sessions but don't keep these).
export const RIDER_PRACTICE_ROLES = ["admin", "barn_manager", "trainer"];
export const RIDER_PRACTICE_ITEM = { to: "/rider-practice", label: "Practice Lists", icon: "clipboard" };

export function withRiderPractice(sections, available) {
  if (!available) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === RIDER_PRACTICE_ITEM.to))) return sections;
  const at = sections.findIndex(hasTrainingLog);
  if (at < 0) return sections;
  return sections.map((section, i) => {
    if (i !== at) return section;
    const after = section.items.findIndex((item) => item.to === "/training") + 1;
    return { ...section, items: [...section.items.slice(0, after), RIDER_PRACTICE_ITEM, ...section.items.slice(after)] };
  });
}

// FF-20: facility maintenance, shown only where the server says it is switched on.
const MAINTENANCE_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent"];
export const MAINTENANCE_ITEM = { to: "/maintenance", label: "Maintenance", icon: "wrench" };
const MAINTENANCE_SECTIONS = ["Operations", "Facility", "My Horse", "Guardian"];

export function withMaintenance(sections, available) {
  if (!available || !sections.length) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === MAINTENANCE_ITEM.to))) return sections;
  const found = MAINTENANCE_SECTIONS.map((label) => sections.findIndex((section) => section.label === label)).find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, MAINTENANCE_ITEM] } : section));
}

// FF-09-R006: Need help, shown to barn staff only where the server has it (lib/careHelp.js).
export const CARE_HELP_ITEM = { to: HELP_HOME, label: "Need Help", icon: "alert" };   // "support" is the Support page's

export function withCareHelp(sections, available, role) {
  if (!available || !sections.length || !CARE_HELP_STAFF_ROLES.includes(role)) return sections;
  if (sections.some((section) => section.items.some((item) => item.to === CARE_HELP_ITEM.to))) return sections;
  const found = ["Daily Work", "Operations", "Trainer"].map((label) => sections.findIndex((section) => section.label === label))
    .find((i) => i >= 0);
  const at = found === undefined ? 0 : found;
  return sections.map((section, i) => (i === at ? { ...section, items: [...section.items, CARE_HELP_ITEM] } : section));
}

// FF-46-R003/R004: service openings, for the people who manage them, only where the server says they are switched on.
// Each menu shows them once, after the item named here. lib/roleNavigation.js must not hold them: the search box reads
// that list as it stands, so an item in it is offered whether or not the feature is on.
const SERVICE_OPENINGS_AFTER = { admin: "/inventory", barn_owner: "/inventory", barn_manager: "/inventory", trainer: "/barn-locations" };
export const SERVICE_OPENINGS_ITEM = { to: "/operations/service-openings", label: "Service Openings", icon: "clipboard" };

export function withServiceOpenings(sections, available, role) {
  const beside = (item) => item.to === SERVICE_OPENINGS_AFTER[role];
  const at = available ? sections.findIndex((section) => section.items.some(beside)) : -1;
  if (at < 0) return sections;
  return sections.map((section, i) => {
    if (i !== at) return section;
    const after = section.items.findIndex(beside) + 1;
    return { ...section, items: [...section.items.slice(0, after), SERVICE_OPENINGS_ITEM, ...section.items.slice(after)] };
  });
}

export const ESTIMATE_REVIEWS_ITEM = { to: "/estimate-reviews", label: "Estimate Reviews", end: true };

// FF-28-R001 PR 1 (COMMS_FEATURES=messages_navigation): where the server offers Messages' views, the one Messages item
// becomes All Messages and Message Drafts, in its place. Each has its own address, as the menu matches on the path.
const isMessagesItem = (item) => item.to === "/messaging" && item.label === "Messages";
export const ALL_MESSAGES_ITEM = { to: "/messaging", label: "All Messages", icon: "messages", end: true };
export const MESSAGE_DRAFTS_ITEM = { to: "/messaging/drafts", label: "Message Drafts", icon: "documents" };
// FF-28-R001 Unread: offered where the opened record is kept too (opened_state).
export const UNREAD_MESSAGES_ITEM = { to: "/messaging/unread", label: "Unread Messages", icon: "messages" };

export function withMessageViews(sections, views) {
  if (!views?.includes("all") || !views.includes("drafts")) return sections;
  return sections.map((section) => ({ ...section,
    items: section.items.flatMap((item) => (isMessagesItem(item)
      ? [ALL_MESSAGES_ITEM, ...(views.includes("unread") ? [UNREAD_MESSAGES_ITEM] : []), MESSAGE_DRAFTS_ITEM] : [item])) }));
}

// Added to the end of the first section where the rider directory is open (below).
export const RIDER_PROFILES_ITEM = { to: "/rider-profiles", label: "Rider Profiles", icon: "profile" };

export function useSidebarNavigation(user, pathname) {
  const arrivals = useArrivalsAvailable(ARRIVAL_ROLES.includes(user?.role));
  const groupVisits = useGroupVisitsAvailable(
    [...GROUP_VISIT_MANAGEMENT_ROLES, ...GROUP_VISIT_OWNER_SIDE_ROLES].includes(user?.role));
  const navSections = user ? getRoleNavigation(user) : [];
  const trainingEvents = opensTrainingEvents(user, useTrainingEventCapabilities(Boolean(user)));
  const maintenance = useMaintenanceCapabilities(MAINTENANCE_ROLES.includes(user?.role));
  const riderAssessments = useRiderAssessmentsAvailable(navSections.some(hasTrainingLog));
  const directoryAllowed = Boolean(user && canBrowseRiderDirectory(user));
  const practiceAvailable = useRiderPracticeAvailable(directoryAllowed);
  const riderPractice = practiceAvailable && RIDER_PRACTICE_ROLES.includes(user?.role);
  const instructionReviews = useInstructionReviewsAvailable(INSTRUCTION_REVIEW_STAFF_ROLES.includes(user?.role));
  const careHelp = useCareHelpAvailable(CARE_HELP_STAFF_ROLES.includes(user?.role));
  const serviceOpenings = useServiceOpeningsAvailable(Boolean(SERVICE_OPENINGS_AFTER[user?.role]));
  const riderOwnsHorse = useRiderOwnsHorse(user?.role === "rider");
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const messageViews = useMessageViews(user, barn, navSections.some((section) => section.items.some(isMessagesItem))).views;
  const sections = withServiceOpenings(withMessageViews(withCareHelp(withRiderHorses(withInstructionReviews(withGroupVisits(withRiderPractice(withRiderAssessments(
    withMaintenance(withTrainingEvents(withArrivals(navSections, arrivals), trainingEvents), Boolean(maintenance?.enabled)), riderAssessments), riderPractice),
    groupVisits, user?.role), instructionReviews, user?.role), riderOwnsHorse), careHelp, user?.role), messageViews), serviceOpenings, user?.role);
  const shownSections = practiceAvailable && directoryAllowed
    ? sections.map((section, index) => index === 0 ? { ...section, items: [...section.items,
      RIDER_PROFILES_ITEM] } : section)
    : sections;
  const estimateReviews = useEstimateReviewLink(user, pathname);
  return { shownSections, estimateReviews };
}
