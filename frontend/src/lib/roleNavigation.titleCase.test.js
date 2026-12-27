// Menu labels follow the title rules: a capital on the first letter of each word (17 Dec 2026, made a standing
// rule 19 Dec), three words or fewer with "&" counted as a word (17 Dec), and the short joining words below kept
// lowercase unless first or last (19 Dec, "Keep them lowercase"). Lead's ruling, 19 Dec: the check walks the menus
// this file exports and builds, never a regex over its source; a word with no lowercase letter (AI, "&") passes as
// written; an exception is an exact label with its reason, added in the PR that adds the label. The walk also takes
// every entry the side menu adds where the server says a feature is on (components/useSidebarNavigation.js and
// lib/riderHorsesCapability.js export each one), as those never pass through this file's menus.
import * as menus from "./roleNavigation";
import { getRoleNavigation, PLATFORM_RETURN_SECTION } from "./roleNavigation";
import { SERVICE_PROVIDER_ROLES } from "./roleLanding";
import * as sidebarEntries from "../components/useSidebarNavigation";
import * as riderHorseEntries from "./riderHorsesCapability";

// The joining words of three letters or fewer. Longer ones (From, With, Into, Over) take a capital.
const SMALL_WORDS = new Set(["a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet", "as", "at", "by", "in",
  "of", "on", "per", "to", "via"]);
// Exact labels that may break the capitals rule, with the reason ("phrasal verb" for Bring In ..., lead 19 Dec).
const CASE_EXCEPTIONS = {};
// Exact labels that may be longer than three words, with the reason.
const LENGTH_EXCEPTIONS = {};

const firstLetter = (word) => (word.match(/\p{L}/u) || [""])[0];
const bareWord = (word) => word.replace(/^[^\p{L}]+|[^\p{L}]+$/gu, "");

const caseProblems = (label) => {
  const words = label.trim().split(/\s+/);
  return words.flatMap((word, index) => {
    if (!/\p{Ll}/u.test(word)) return [];  // "&", AI, numbers
    const edge = index === 0 || index === words.length - 1;
    const small = SMALL_WORDS.has(bareWord(word).toLowerCase());
    if (small && !edge) return word === word.toLowerCase() ? [] : [`"${word}" is a joining word and stays lowercase`];
    const letter = firstLetter(word);
    return letter === letter.toUpperCase() ? [] : [`"${word}" needs a capital`];
  });
};

const wordCount = (label) => label.trim().split(/\s+/).length;

const labelsOf = (sections) => sections.flatMap((section) => [section.label, ...section.items.map((entry) => entry.label)]);

const ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "parent", "rider",
  "horse_owner", ...SERVICE_PROVIDER_ROLES, "someone_else"];
// Every capability that adds or renames a menu entry in getRoleNavigation, off and on.
const CAPABILITIES = [
  {},
  { draft_invoices: true },
  { manage_invoices: true, manage_responsibilities: true, my_bills: true, trainer_agreements: true,
    review_responsibility: true, historical_bills: true },
];
const built = ROLES.flatMap((role) => CAPABILITIES.flatMap((billing_capabilities) => [false, true].flatMap((purchase_orders) => [
  { id: "u", role, barn_id: "barn", minor_status: "adult", billing_capabilities, purchase_orders },
  { id: "u", role, minor_status: "adult", billing_capabilities, purchase_orders },  // no barn: an individual owner
])));

const exported = Object.values(menus).filter((value) => Array.isArray(value)
  && value.every((section) => typeof section?.label === "string" && Array.isArray(section.items)));
const added = [...Object.values(sidebarEntries), ...Object.values(riderHorseEntries)]
  .filter((value) => typeof value?.label === "string" && typeof value?.to === "string");
const ALL_LABELS = [...new Set([
  ...exported.flatMap(labelsOf),
  ...labelsOf([PLATFORM_RETURN_SECTION]),
  ...built.flatMap((user) => labelsOf(getRoleNavigation(user))),
  ...added.map((entry) => entry.label),
])].sort();

test("the walk reaches every exported menu and every entry a capability adds or renames", () => {
  expect(exported.length).toBeGreaterThanOrEqual(12);
  for (const label of ["Preparation", "Invoice Drafts", "Trainer Agreements", "Manage Invoices", "My Bills", "Owner Portal",
    "Purchasing", "Purchase Orders", "Billing Setup", "Who Pays", "Admin Portal"]) {
    expect(ALL_LABELS).toContain(label);
  }
});

test("the walk reaches every entry the side menu adds where a feature is on", () => {
  expect(added.length).toBeGreaterThanOrEqual(16);
  for (const label of ["Arrivals & Departures", "Professional Visits", "Changed Instructions", "Training Events",
    "Rider Assessments", "Practice Lists", "Maintenance", "Need Help", "Service Openings", "Estimate Reviews",
    "All Messages", "Unread Messages", "Message Drafts", "Rider Profiles", "My Horses"]) {
    expect(added.map((entry) => entry.label)).toContain(label);
  }
});

test("the check itself tells a title from a sentence", () => {
  for (const good of ["Today's Tasks", "Turnout & Bring-In", "Reports & Downloads", "Saved From AI", "Rehab & Rest",
    "AI Assistant", "Log In", "Care by Horse", "Vaccines and Coggins"]) {
    expect([good, caseProblems(good)]).toEqual([good, []]);
  }
  for (const bad of ["Manage invoices", "Sign up", "Log in", "Care By Horse", "My bills", "the Barn"]) {
    expect(caseProblems(bad)).not.toEqual([]);
  }
});

test.each(ALL_LABELS)("menu label %p has a capital on each word, joining words aside", (label) => {
  if (CASE_EXCEPTIONS[label]) return;
  expect(caseProblems(label)).toEqual([]);
});

test.each(ALL_LABELS)("menu label %p has three words or fewer", (label) => {
  if (LENGTH_EXCEPTIONS[label]) return;
  expect(wordCount(label)).toBeLessThanOrEqual(3);
});

test("every exception names a label the menus still show, with its reason", () => {
  for (const exceptions of [CASE_EXCEPTIONS, LENGTH_EXCEPTIONS]) {
    for (const [label, reason] of Object.entries(exceptions)) {
      expect(ALL_LABELS).toContain(label);
      expect(typeof reason === "string" && reason.length > 0).toBe(true);
    }
  }
});
