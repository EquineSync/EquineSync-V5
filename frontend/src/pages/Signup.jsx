import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams, Link } from "react-router-dom";
import { GUARDIAN_SIGNUP, selfSignupRefusal } from "../lib/signupBirthdate";
import { useAuth } from "../context/AuthContext";
import { api, tokens } from "../lib/api";
import { Logo } from "../components/Logo";
import { AccountCard, AccountShell } from "../components/AccountShell";
import { BUTTON_PRIMARY } from "../lib/siteButtons";
import { PasswordInput } from "../components/PasswordInput";
import PurchaseTerms from "../components/PurchaseTerms";
import { Check, ArrowRight, ArrowLeft } from "lucide-react";
import {
  CONTACT_SALES_MAILTO, CYCLE_LABEL, CYCLE_SENTENCE, CYCLE_SUFFIX, PLAN_ORDER, availableCycles, cycleSavingsPct, effectiveCycle,
  firstAvailableCycle, formatCents, isPlanCheckoutable, priceCentsForCycle, sortPlans,
} from "../lib/subscriptionBilling";
import {
  ENROLLMENT_CONTEXT_BY_ID, ENROLLMENT_PATH_BY_ROLE, FACILITY_CONTACT_FIELDS, FACILITY_SERVICES, PROFILE_TYPE_BY_ID,
} from "../lib/enrollmentPaths";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { isNativeShell } from "../lib/nativeShell";

// Phase 15.C — these recommendations map the marketplace role pick (Step 0)
// to a default tier from the pricing addendum. Invited owner-portal access is
// still free, but self-signup horse owners should see the Individual Owner plan.
const ROLE_TO_PLAN = {
  horse_owner: "individual_owner",
  rider: "free",
  parent: "free",
  trainer: "trainer_no_lesson",
  service_provider: "service_provider_free",
  barn_owner: "starter_barn",
};
const LOCAL_FREE_TIERS = new Set(["free", "service_provider_free"]);

const PLAN_TIER_TO_ROLE = {
  free: "horse_owner",
  individual_owner: "horse_owner",
  private_owner_plus: "horse_owner",
  service_provider_free: "service_provider",
  service_provider_premium: "service_provider",
  starter_barn: "barn_owner",
  advanced_barn: "barn_owner",
  elite_barn: "barn_owner",
  trainer_no_lesson: "trainer",
  trainer_lesson_15: "trainer",
  trainer_lesson_50: "trainer",
};

// Lead's ruling, 10 Nov 2026: "free" is for owners a barn invites, never a self-serve horse owner's choice at sign-up.
// Founder's 21m: an account the server asks to pay before access (payment_required on the account sign-up just made;
// core/paywall_gate.py decides, the page keeps no list of gated roles) chooses among the paid plans of its own role,
// which are the only ones the server lets it finalize. A custom contract is a barn's.
export const plansShownFor = (role, plans, paymentRequired = false) => {
  const paid = (plans || []).filter(
    (p) => p.contact_sales || !(LOCAL_FREE_TIERS.has(p.tier_code) || p.monthly_price_cents === 0));
  if (role === "horse_owner") return paid;
  if (!paymentRequired) return plans || [];
  return paid.filter((p) => (p.contact_sales ? role === "barn_owner" : PLAN_TIER_TO_ROLE[p.tier_code] === role));
};

const ROLE_OPTIONS = [
  { id: "horse_owner", label: "Horse Owner", blurb: "Track your horse's care, billing, progress.", recommendedTier: "individual_owner" },
  { id: "rider", label: "Rider", blurb: "Log sessions, follow your training plan.", recommendedTier: "free" },
  { id: "parent", label: "Parent / Guardian", blurb: "Follow your rider's lessons and care.", recommendedTier: "free" },
  { id: "trainer", label: "Trainer", blurb: "Start with trainer intake and assigned-work visibility.", recommendedTier: "trainer_no_lesson" },
  { id: "barn_owner", label: "Barn Owner / Manager", blurb: "Run a full operation under one roof.", recommendedTier: "starter_barn" },
  { id: "service_provider", label: "Service Provider", blurb: "Connect with barns that need your craft.", recommendedTier: "service_provider_free" },
];

const buildPlanFeatureRows = (plan) => {
  const limits = plan?.feature_limits || {};
  if (plan?.tier_code === "free") return ["1 invited owner profile"];
  if (plan?.tier_code === "service_provider_free" || plan?.tier_code === "service_provider_premium") {
    return ["1 provider profile"];
  }
  const rows = [];
  if (limits.horses != null && limits.horses > 0) {
    rows.push(`Up to ${limits.horses} horse${limits.horses === 1 ? "" : "s"}`);
  }
  if (limits.users != null && limits.users > 0) {
    rows.push(`Up to ${limits.users} user${limits.users === 1 ? "" : "s"}`);
  }
  return rows;
};

// FD-2026-09-09-06 — required sign-up fields per public enrollment path
// (core/signup_requirements.py enforces the same rule server-side). Fields
// marked required must be filled before the account is created; `options`
// are the closed vocabularies the API accepts.
const HORSE_RELATIONSHIP_OPTIONS = [
  ["owner", "Owner"], ["co_owner", "Co-owner"], ["lessee", "Lessee"], ["authorized_agent", "Authorized agent"],
  ["rider", "Rider"], ["guardian", "Parent / guardian"], ["staff", "Staff"],
];
const TRAINER_ROLE_TYPE_OPTIONS = [
  ["independent", "Independent trainer"], ["facility_trainer", "Facility trainer"], ["clinician", "Clinician"],
];
const FACILITY_ROLE_OPTIONS = [
  ["owner", "Owner"], ["manager", "Manager"], ["authorized_agent", "Authorized agent"],
];
const PROVIDER_TYPE_OPTIONS = [
  ["veterinarian", "Veterinarian"], ["farrier", "Farrier"], ["bodyworker", "Body worker"],
  ["dentist", "Equine dentist"], ["hauler", "Hauler"], ["other", "Other service provider"],
];
const BILLING_IDENTITY_OPTIONS = [["individual", "Individual"], ["business", "Business"]];

// Founder finding 24 Sep 2026: country and state are chosen from lists, the
// United States first and the states A to Z; outside the US and Canada the
// state or province is typed.
const COUNTRY_OPTIONS = [
  "United States", "Australia", "Canada", "France", "Germany", "Ireland", "Mexico",
  "Netherlands", "New Zealand", "United Kingdom",
];
const US_STATES = [
  "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
  "District of Columbia", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas",
  "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi",
  "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico", "New York",
  "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island",
  "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
  "West Virginia", "Wisconsin", "Wyoming",
];
const CA_PROVINCES = [
  "Alberta", "British Columbia", "Manitoba", "New Brunswick", "Newfoundland and Labrador", "Northwest Territories",
  "Nova Scotia", "Nunavut", "Ontario", "Prince Edward Island", "Quebec", "Saskatchewan", "Yukon",
];
const REGION_OPTIONS_BY_COUNTRY = { "United States": US_STATES, Canada: CA_PROVINCES };

// Founder finding 24 Sep 2026: breed is chosen from an inclusive list, crosses
// included, with Grade and Other for everything else. Values are the labels.
const BREED_NAMES = [
  "Akhal-Teke", "American Paint Horse", "American Quarter Horse", "American Saddlebred", "Andalusian",
  "Appaloosa", "Appendix Quarter Horse", "Arabian", "Arabian Cross", "Belgian Draft", "Belgian Warmblood",
  "Clydesdale", "Cob", "Connemara", "Connemara Cross", "Criollo", "Curly Horse", "Danish Warmblood",
  "Draft Cross", "Dutch Warmblood (KWPN)", "Fell Pony", "Fjord", "Friesian", "Friesian Cross", "Gypsy Vanner",
  "Gypsy Vanner Cross", "Hackney", "Haflinger", "Hanoverian", "Holsteiner", "Icelandic", "Irish Draught",
  "Irish Sport Horse", "Knabstrupper", "Lipizzaner", "Lusitano", "Miniature Horse", "Missouri Fox Trotter",
  "Morgan", "Mule", "Mustang", "National Show Horse", "New Forest Pony", "Oldenburg", "Paso Fino",
  "Percheron", "Peruvian Paso", "Pony (unspecified)", "Pony of the Americas", "Quarter Horse Cross",
  "Rocky Mountain Horse", "Selle Français", "Shetland Pony", "Shire", "Standardbred", "Suffolk Punch",
  "Swedish Warmblood", "Tennessee Walking Horse", "Thoroughbred", "Thoroughbred Cross", "Trakehner",
  "Warmblood (unspecified)", "Warmblood Cross", "Welsh Cob", "Welsh Pony", "Welsh Cross", "Westphalian",
  "Grade / unknown", "Other",
];
const BREED_OPTIONS = BREED_NAMES.map((b) => [b, b]);
const LICENSED_PROVIDER_TYPES = new Set(["veterinarian", "farrier"]);

const ROLE_PROFILE_FIELDS = {
  horse_owner: [
    { name: "horse_name", label: "Your horse's name", placeholder: "", required: true },
    { name: "horse_relationship", label: "Your relationship to the horse", options: HORSE_RELATIONSHIP_OPTIONS, required: true },
    { name: "facility_association", label: "Stable or facility (if applicable)", placeholder: "Where the horse is kept" },
    { name: "horse_breed", label: "Breed", options: BREED_OPTIONS },
    { name: "horse_age", label: "Age (years)", type: "number", min: 0, max: 50, placeholder: "Optional" },
    { name: "discipline", label: "Discipline", placeholder: "Dressage, jumping, trail…" },
  ],
  rider: [
    { name: "discipline", label: "Discipline", placeholder: "Dressage, jumping, trail…" },
    { name: "skill_level", label: "Skill level", placeholder: "Beginner / Intermediate / Advanced" },
    { name: "goals", label: "What are you working towards?", placeholder: "Optional", textarea: true },
  ],
  trainer: [
    { name: "display_name", label: "Business or individual display name", placeholder: "How clients will see you", required: true },
    { name: "facility_affiliation", label: "Facility affiliation", placeholder: "Facility name, or Independent", required: true },
    { name: "service_area", label: "Service area", placeholder: "City, region, or radius", required: true },
    { name: "role_type", label: "Trainer role type", options: TRAINER_ROLE_TYPE_OPTIONS, required: true },
    { name: "specialties", label: "Specialties", placeholder: "e.g. Hunter/Jumper, Eventing" },
    { name: "years_experience", label: "Years of experience", placeholder: "Optional" },
    { name: "certifications", label: "Certifications", placeholder: "Optional", textarea: true },
  ],
  barn_owner: [
    { name: "facility_name", label: "Facility legal or display name", placeholder: "", required: true },
    { name: "facility_address", label: "Facility physical address", placeholder: "Street, city, state, postal code", required: true },
    { name: "facility_role", label: "Your facility role authority", options: FACILITY_ROLE_OPTIONS, required: true },
    { name: "stall_capacity", label: "Stall capacity", placeholder: "Approx. number of stalls" },
    { name: "boarding_options", label: "Boarding options", placeholder: "Full / Pasture / Self-care…", textarea: true },
  ],
  service_provider: [
    { name: "provider_type", label: "Provider type", options: PROVIDER_TYPE_OPTIONS, required: true },
    { name: "billing_identity", label: "Billing identity", options: BILLING_IDENTITY_OPTIONS, required: true },
    { name: "service_area", label: "Service area", placeholder: "City, region, or radius", required: true },
    { name: "credential_license", label: "License / credential number", placeholder: "Required for veterinarians and farriers", requiredWhen: (p) => LICENSED_PROVIDER_TYPES.has(p.provider_type) },
    { name: "service_radius_miles", label: "Service radius (miles)", placeholder: "Optional" },
    { name: "bio", label: "Short bio", placeholder: "Optional", textarea: true },
  ],
};

const LIMITED_TRIAL_PROFILE_FIELDS = [
  { name: "horse_name", label: "Horse's name", placeholder: "", required: true },
  { name: "horse_relationship", label: "Your relationship to the horse", options: HORSE_RELATIONSHIP_OPTIONS, required: true },
  { name: "facility_or_provider_name", label: "Boarding facility, trainer, or provider", placeholder: "Name", required: true },
  { name: "facility_or_provider_contact", label: "Facility, trainer, or provider contact", placeholder: "Email or phone", required: true },
  { name: "relationship_to_horse", label: "Anything else about your connection to the horse", placeholder: "Rider, parent/guardian, staff, leasee…", textarea: true },
];

// The four decided paths; riders keep the lighter invite-first fallback.
const REQUIRED_PATH_ROLES = new Set(["horse_owner", "trainer", "barn_owner", "service_provider"]);

// FD-2026-09-09-30 — the profile fields per public profile type. The server
// (core/signup_profile_types.py) fixes the type's own values (a farrier's
// provider type, a facility owner's facility role) and enforces the same
// required fields; `kind: "services"` renders the facility service
// checkboxes with a disciplines list under each lesson option.
const TRAINER_COMMON_FIELDS = ROLE_PROFILE_FIELDS.trainer;
const PROVIDER_COMMON_FIELDS = [
  { name: "billing_identity", label: "Billing identity", options: BILLING_IDENTITY_OPTIONS, required: true },
  { name: "service_area", label: "Service area", placeholder: "City, region, or radius", required: true },
  { name: "service_radius_miles", label: "Service radius (miles)", placeholder: "Optional" },
  { name: "bio", label: "Short bio", placeholder: "Optional", textarea: true },
];
const FACILITY_COMMON_FIELDS = [
  { name: "facility_name", label: "Facility legal or display name", placeholder: "", required: true },
  { name: "facility_address", label: "Facility physical address", placeholder: "Street, city, state, postal code", required: true },
  { name: "facility_services", label: "Services offered (select all that apply)", kind: "services", required: true },
  { name: "stall_capacity", label: "Stall capacity", placeholder: "Approx. number of stalls" },
  { name: "boarding_options", label: "Boarding options", placeholder: "Full / Pasture / Self-care…", textarea: true },
];
const LICENSE_REQUIRED = { name: "credential_license", label: "License / credential number", placeholder: "Required", required: true };
const LICENSE_OPTIONAL = { name: "credential_license", label: "License / credential number", placeholder: "Optional" };
const PROFILE_TYPE_PROFILE_FIELDS = {
  horse_owner: ROLE_PROFILE_FIELDS.horse_owner,
  horse_trainer: TRAINER_COMMON_FIELDS,
  horse_trainer_lesson_program: [
    ...TRAINER_COMMON_FIELDS,
    { name: "lesson_disciplines_taught", label: "Disciplines taught in your lesson program", placeholder: "Comma-separated, e.g. Hunter/Jumper, Dressage", required: true },
  ],
  equine_facility_owner: FACILITY_COMMON_FIELDS,
  equine_facility_manager: FACILITY_COMMON_FIELDS,
  veterinarian_equine_health_professional: [LICENSE_REQUIRED, ...PROVIDER_COMMON_FIELDS],
  farrier: [LICENSE_REQUIRED, ...PROVIDER_COMMON_FIELDS],
  bodyworker: [LICENSE_OPTIONAL, ...PROVIDER_COMMON_FIELDS],
  other_equine_service_provider: [
    { name: "provider_type_detail", label: "The type of service you provide", placeholder: "Hauling, dentistry, saddle fitting…", required: true },
    LICENSE_OPTIONAL,
    ...PROVIDER_COMMON_FIELDS,
  ],
  rider_lesson_participant: [
    ...FACILITY_CONTACT_FIELDS,
    { name: "discipline", label: "Discipline", placeholder: "Dressage, jumping, trail…" },
    { name: "skill_level", label: "Skill level", placeholder: "Beginner / Intermediate / Advanced" },
  ],
  parent_guardian_of_rider: [
    ...FACILITY_CONTACT_FIELDS,
    { name: "rider_name", label: "Your rider's name", placeholder: "Optional" },
  ],
  prospective_horse_owner: [
    { name: "ownership_interest", label: "What you are looking for", placeholder: "Breed, discipline, budget, timing…", textarea: true, required: true },
    { name: "facility_association", label: "Facility or trainer helping you (if any)", placeholder: "Optional" },
  ],
  other: [
    { name: "connection_description", label: "How you are connected to horses", placeholder: "", textarea: true, required: true },
  ],
};
// The profile step's heading names what its fields ask about: the profile type's own, or its role's.
const PROFILE_HEADINGS = {
  horse_owner: "Tell Us About Your Horse",
  rider: "Tell Us About Your Riding",
  parent: "Tell Us About Your Rider",
  trainer: "Tell Us About Your Training Business",
  barn_owner: "Tell Us About Your Facility",
  service_provider: "Tell Us About the Services You Provide",
  prospective_horse_owner: "Tell Us About the Horse You're Looking For",
  other: "Tell Us About Your Connection to Horses",
};
const LESSON_SUFFIX = (key) => key.split("_").pop();
const profileFieldMissing = (f, profileValues) => {
  if (f.kind === "services") {
    const chosen = profileValues.facility_services || [];
    if (!chosen.length) return true;
    if (FACILITY_SERVICES.some((o) => o.asksDisciplines && chosen.includes(o.key) && !String(profileValues[`lesson_disciplines_${LESSON_SUFFIX(o.key)}`] || "").trim())) return true;
    if (chosen.includes("other") && !String(profileValues.facility_services_other || "").trim()) return true;
    return false;
  }
  return isFieldRequired(f, profileValues) && !String(profileValues[f.name] || "").trim();
};
const SIGNUP_FIELD_LABELS = {
  phone: "Phone", country: "Country", state: "State or province",
  accept_terms: "consent to the Terms of Service", accept_privacy: "consent to the Privacy Policy",
};

const isFieldRequired = (f, profileValues) => !!f.required || (typeof f.requiredWhen === "function" && f.requiredWhen(profileValues));

// #1587: on the web a reload fetches the current page and its versions; re-ticking the boxes would send the same ones.
export const LEGAL_VERSIONS_CHANGED_ON_WEB =
  "We couldn't confirm this page shows the current Terms of Service and Privacy Policy. Reload it to read them, then agree again.";
// The native app bundles this page and its versions, so a reload shows the same ones; only an update can help.
export const LEGAL_VERSIONS_CHANGED_IN_APP =
  "We couldn't confirm this app shows the current Terms of Service and Privacy Policy. Update the app to read them, then agree again.";
// A page or app newer than the server (it was deployed first): neither a reload nor an update brings it closer, and
// re-ticking the boxes sends the same versions; the server accepts them once it is deployed with them.
export const LEGAL_VERSIONS_AHEAD_ON_WEB =
  "This page shows a newer Terms of Service or Privacy Policy than our server has yet. Try again later.";
export const LEGAL_VERSIONS_AHEAD_IN_APP =
  "This app shows a newer Terms of Service or Privacy Policy than our server has yet. Try again later.";

// #1587 (lead, 15 Dec): load the current page before asking again, and keep what the person typed, except the password.
// After a version refusal the page that showed the refused versions stays shut (both boxes and Create Account) while
// it is open; sign-up opened again within the same loaded page stays shut too, until 15 minutes after the refusal. On
// the web what was typed is kept in this tab for the reload, with the versions the server named, and filled in once on
// the page it was kept for, if it was last saved within 15 minutes. Leaving sign-up within the app forgets it: it is
// for the reload, and the next person at a shared computer mustn't find it. The password, its second copy, the two
// boxes and the role (the address says it) are never kept. A tab that refuses storage reloads to an empty form.
export const SIGNUP_KEPT_KEY = "equinesync.signup.kept";
export const SIGNUP_KEPT_MAX_AGE_MS = 15 * 60 * 1000;
// Filled in on a page that shows the versions the server named.
export const SIGNUP_KEPT_NOTE =
  "We kept what you typed, except your password. Type your password again, then read and agree to the current Terms of Service and Privacy Policy.";
// Filled in on a page that doesn't (its versions are older or newer); what it shows instead is said beside it, if any.
export const SIGNUP_KEPT_PASSWORD_NOTE = "We kept what you typed, except your password. Type your password again.";
const KEPT_FORM_FIELDS = ["first_name", "last_name", "email", "phone", "location", "country", "state", "birthdate"];
const KEPT_VALUE_TYPES = new Set(["string", "number", "boolean"]);
const keptValue = (v) => KEPT_VALUE_TYPES.has(typeof v) || (Array.isArray(v) && v.every((x) => typeof x === "string"));

const keptFormOf = (form) => Object.fromEntries(
  KEPT_FORM_FIELDS.filter((k) => typeof form?.[k] === "string").map((k) => [k, form[k]]));
const keptProfileOf = (profile) => (profile && typeof profile === "object" && !Array.isArray(profile)
  ? Object.fromEntries(Object.entries(profile).filter(([, v]) => keptValue(v)))
  : {});
export const serverVersionsOf = (detail) => (
  typeof detail?.terms_version === "string" && typeof detail?.privacy_version === "string"
    ? { terms_version: detail.terms_version, privacy_version: detail.privacy_version }
    : null);
const pageShows = (server) => !!server && server.terms_version === TERMS_VERSION && server.privacy_version === PRIVACY_VERSION;
// Versions are ISO dates, so they compare as text. Ahead: this page shows a newer version of one document than the
// server named and the same or newer of the other, so no reload or update can bring it closer. Missing versions, or
// the page's own (which a correct server never names in a refusal), aren't ahead.
export const pageAhead = (server) => !!server && !pageShows(server)
  && TERMS_VERSION >= server.terms_version && PRIVACY_VERSION >= server.privacy_version;
// FF-02-R009: the server named a pair this page doesn't show and isn't ahead of, so a reload (or an update) can help.
export const pageBehind = (server) => !!server && !pageShows(server) && !pageAhead(server);

// The refusal of this loaded page's versions: the server's versions and when. A reload loads the page afresh and
// forgets it; moving within the app and back to sign-up doesn't, until 15 minutes after the refusal.
let refusedHere = null;
export const __forgetRefusalForTests = () => { refusedHere = null; };
const refusalHolds = () => !!refusedHere && Date.now() - refusedHere.at <= SIGNUP_KEPT_MAX_AGE_MS;

// Each save is dated, so what was kept lasts 15 minutes from the last change.
const keepTyped = (path, server, form, profile) => {
  try {
    window.sessionStorage.setItem(SIGNUP_KEPT_KEY, JSON.stringify({
      path, saved_at: Date.now(), server, form: keptFormOf(form), profile: keptProfileOf(profile),
    }));
  } catch {
    // Storage refused: the reload starts from an empty form.
  }
};

const forgetKept = () => {
  try {
    window.sessionStorage.removeItem(SIGNUP_KEPT_KEY);
  } catch {
    // Nothing could be kept either.
  }
};

// Read once and removed, whatever it holds; only an entry for this address, kept recently, is used.
const takeKept = (path) => {
  let raw;
  try {
    raw = window.sessionStorage.getItem(SIGNUP_KEPT_KEY);
    if (raw !== null) window.sessionStorage.removeItem(SIGNUP_KEPT_KEY);
  } catch {
    return null;
  }
  let kept;
  try {
    kept = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!kept || typeof kept !== "object" || kept.path !== path || typeof kept.saved_at !== "number") return null;
  const age = Date.now() - kept.saved_at;
  if (!Number.isFinite(age) || age < 0 || age > SIGNUP_KEPT_MAX_AGE_MS) return null;
  return {
    form: keptFormOf(kept.form),
    profile: keptProfileOf(kept.profile),
    server: serverVersionsOf(kept.server),
  };
};

const describeSignupError = (detail) => {
  if (!detail) return "Could not create your account.";
  if (typeof detail === "string") return detail;
  if (detail.code === "signup_fields_required") {
    const missing = (detail.missing || []).map((m) => SIGNUP_FIELD_LABELS[m] || m.replace(/_/g, " "));
    const invalid = Object.keys(detail.invalid || {}).map((k) => k.replace(/_/g, " "));
    const parts = [];
    if (missing.length) parts.push(`Please complete: ${missing.join(", ")}.`);
    if (invalid.length) parts.push(`Please choose a valid value for: ${invalid.join(", ")}.`);
    return parts.join(" ") || detail.message || "Please complete the required fields.";
  }
  return detail.message || "Could not create your account.";
};

// An age refusal names who can act and where (lead, 9 Nov 2026): never a dead end.
export const SignupError = ({ err, next }) => (err ? (
  <div className="mt-5 text-[15px]" role="alert" data-testid="signup-error">
    <div className="text-equine-clay font-medium">{err}</div>
    {next?.path && (
      <a href={next.path} className="mt-2 inline-block text-equine-ink underline" data-testid="signup-error-next">{next.label}</a>
    )}
  </div>
) : null);

const STEPS = ["Account", "Profile", "Membership"];

// The cycle a checkout started here bills: the one picked when it can be bought, else the first that can (the plan
// step disables its button when none can). One rule, read by the request and by the words that state the renewal.
const checkoutCycle = (plan, cycle) => (isPlanCheckoutable(plan, cycle) ? cycle : firstAvailableCycle(plan) || cycle);

export default function Signup() {
  const navigate = useNavigate();
  // #1754: the renewal words above the plan list, named by the button that starts the trial's Checkout.
  const purchaseTermsId = useId();
  const [params] = useSearchParams();
  const here = useLocation();
  const { setSession, refreshMe } = useAuth();
  // FD-2026-09-11-03: inside the native shell paid tiers are bought through store billing.
  const nativeShell = isNativeShell();

  const initialRole = params.get("role");
  const initialEnrollment = params.get("enrollment");
  const initialProfileType = params.get("profile_type");
  const requestedTier = params.get("tier");
  // FD-2026-09-28-38 item 3, Phase B: a provider's client-request email links
  // here with the address the request was made for, so the request attaches
  // to the account they create.
  const prefilledEmail = (params.get("email") || "").trim();
  const selectedEnrollment = ENROLLMENT_CONTEXT_BY_ID[initialProfileType]
    || ENROLLMENT_CONTEXT_BY_ID[initialEnrollment]
    || ENROLLMENT_PATH_BY_ROLE[initialRole];
  const initialIsRole = ROLE_OPTIONS.some((r) => r.id === initialRole);
  const initialEnrollmentRole = selectedEnrollment?.role;
  const initialEnrollmentIsRole = ROLE_OPTIONS.some((r) => r.id === initialEnrollmentRole);
  const resolvedInitialRole = initialIsRole ? initialRole : initialEnrollmentIsRole ? initialEnrollmentRole : "";
  const requestedTierRole = PLAN_TIER_TO_ROLE[requestedTier];
  // A link naming the free plan for a horse owner falls back to the owner plan (lead's ruling, 10 Nov 2026; the
  // server refuses it too).
  const initialTierFromQuery = requestedTier &&
    PLAN_ORDER.includes(requestedTier) &&
    (!requestedTierRole || requestedTierRole === resolvedInitialRole) &&
    !(resolvedInitialRole === "horse_owner" && LOCAL_FREE_TIERS.has(requestedTier))
    ? requestedTier
    : "";
  const initialTier = selectedEnrollment?.limitedAccess
    ? "free"
    : initialTierFromQuery
    ? initialTierFromQuery
    : initialIsRole
    ? ROLE_TO_PLAN[initialRole] || "free"
    : initialEnrollmentIsRole
    ? ROLE_TO_PLAN[initialEnrollmentRole] || "free"
    : "";

  const [stepIdx, setStepIdx] = useState(0);
  const [form, setForm] = useState({
    first_name: "",
    last_name: "",
    email: prefilledEmail,
    phone: "",
    password: "",
    location: "",
    country: "United States",
    state: "",
    accept_terms: false,
    accept_privacy: false,
    birthdate: "",
    role: resolvedInitialRole,
  });
  // Typed twice so a slip is caught here; only the first is sent.
  const [passwordConfirm, setPasswordConfirm] = useState("");
  const [profile, setProfile] = useState({});
  const [tier, setTier] = useState(initialTier);
  const [signupCycle, setSignupCycle] = useState("monthly");
  // Plan catalog from /api/billing/plans — populated after the account is
  // created (the endpoint requires auth). Falls back to an empty array, which
  // hides the catalog UI and lets the user proceed on Free.
  const [plans, setPlans] = useState([]);
  const [plansFailed, setPlansFailed] = useState(false);
  // What the server said of the account this page just created: it must pay before it reaches the product.
  const [paymentRequired, setPaymentRequired] = useState(false);
  const shownPlans = plansShownFor(form.role, plans, paymentRequired);
  const [err, setErr] = useState("");
  // Where someone else can act on a refusal, kept with the words it belongs to, so it never shows under another error.
  const [errNext, setErrNext] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  // #1587: `refused`, the server refused the versions this loaded page shows, so it doesn't ask again; `unconfirmed`,
  // reloaded after a refusal, this page shows an older version of either document than the server named (a cached
  // page), so it says so and may ask, and the server checks; `ahead`, this page is newer than the server, so it can't
  // do better and asks as usual. In each, on the web, what is typed is kept for a reload.
  const pagePath = `${here.pathname}${here.search}`;
  const [refused, setRefused] = useState(() => (refusalHolds() ? refusedHere : null));
  const [unconfirmed, setUnconfirmed] = useState(null);
  // Set once the account is created: the page can stay for the membership step, and nothing on it warns again.
  const created = useRef(false);
  const [ahead, setAhead] = useState(null);
  const [keptNote, setKeptNote] = useState(null);       // which note: "current" or "password"
  useEffect(() => {
    const kept = takeKept(pagePath);
    if (!kept) return;
    setForm((f) => ({ ...f, ...kept.form }));
    setProfile((p) => ({ ...p, ...kept.profile }));
    if (pageShows(kept.server)) {
      setKeptNote("current");
    } else {
      setKeptNote("password");
      // Older than the server: say so again. Newer: nothing on this page can help. No versions named: nothing known.
      if (pageAhead(kept.server)) setAhead({ server: kept.server });
      else if (kept.server) setUnconfirmed({ server: kept.server });
    }
    // Once, on arrival: the entry is removed as it is read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const keeping = nativeShell ? null : refused || unconfirmed || ahead;
  // Drop the draft on in-app departure or when the last reason to keep it clears.
  // A hard reload unloads the page without running this cleanup.
  const keepForReload = Boolean(keeping);
  useEffect(() => {
    if (keepForReload) return forgetKept;
  }, [keepForReload]);
  useEffect(() => {
    if (keeping && !created.current) keepTyped(pagePath, keeping.server, form, profile);
  }, [keeping, pagePath, form, profile]);
  // The page's own errors (a missing password, unticked boxes, the server's answer) come first; with none, the warning.
  const versionsWords = nativeShell ? LEGAL_VERSIONS_CHANGED_IN_APP : LEGAL_VERSIONS_CHANGED_ON_WEB;
  const warned = !!(refused || unconfirmed);
  const shownErr = err || (warned ? versionsWords : "");
  const shownNext = err
    ? (errNext?.forErr === err ? errNext : null)
    // On the web the way on is a reload of this page (a plain link, so the browser fetches it again).
    : warned && !nativeShell ? { path: pagePath, label: "Reload This Page" } : null;

  const role = ROLE_OPTIONS.find((r) => r.id === form.role);
  const enrollmentContext = selectedEnrollment && selectedEnrollment.role === form.role ? selectedEnrollment : null;
  const limitedAccess = !!enrollmentContext?.limitedAccess;
  // FD-30: a profile type decides the fields; the legacy enrollment ids keep theirs.
  const profileType = enrollmentContext && PROFILE_TYPE_BY_ID[enrollmentContext.id] ? enrollmentContext : null;
  // IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): every sign-up gives a date of birth; the server's
  // profile-type catalog says whether it is on, and refuses a sign-up without one either way.
  const [birthdateRequired, setBirthdateRequired] = useState(false);
  useEffect(() => {
    let alive = true;
    // FF-02-R009 (IDENTITY_FEATURES=account_terms): the catalog names the pair sign-up checks. A page that shows an older
    // version says so now, as a page reloaded after a refusal does (`unconfirmed`), and the server still checks at
    // submit. Read again when the tab comes back into view, so a tab left open across a version change hears of it.
    // Each read is numbered: the latest pair the server names is the one kept (a reload is judged against it), and a
    // success can supersede an earlier success, but a failed refresh supplies no new state. None warns after creation.
    let started = 0;
    let lastApplied = 0;
    const read = () => {
      const sequence = ++started;
      return Promise.resolve().then(() => api.get("/auth/signup/profile-types"))
        .then((r) => {
          if (!alive || sequence < lastApplied || created.current) return;
          lastApplied = sequence;
          setBirthdateRequired(r?.data?.birthdate_required === true);
          const server = serverVersionsOf(r?.data);
          if (pageBehind(server)) {
            setUnconfirmed((previous) => {
              if (previous?.server?.terms_version === server.terms_version
                && previous.server.privacy_version === server.privacy_version) return previous;
              return { server };
            });
          } else if (pageShows(server)) {
            setUnconfirmed(null);
          }
        })
        .catch(() => {});
    };
    read();
    const back = () => { if (document.visibilityState === "visible" && !created.current) read(); };
    document.addEventListener("visibilitychange", back);
    return () => { alive = false; document.removeEventListener("visibilitychange", back); };
  }, []);
  const needsBirthdate = birthdateRequired || !!profileType?.requiresBirthdate || form.role === "rider";
  const ageRefusal = birthdateRequired ? selfSignupRefusal(form.birthdate) : null;
  const profileFields = useMemo(
    () => (profileType
      ? PROFILE_TYPE_PROFILE_FIELDS[profileType.id] || []
      : limitedAccess ? LIMITED_TRIAL_PROFILE_FIELDS : ROLE_PROFILE_FIELDS[form.role] || []),
    [profileType, limitedAccess, form.role],
  );
  const selectedPlanForTier = plans.find((p) => p.tier_code === tier);
  // Terms 4.8 (#1594): a paid plan bought here on the web says that it renews and how to cancel.
  const termsShown = !nativeShell && Boolean(selectedPlanForTier) && !selectedPlanForTier.contact_sales
    && ["monthly", "six_month", "annual"].some((c) => (selectedPlanForTier[`${c}_price_cents`] || 0) > 0);

  useEffect(() => {
    if (!selectedEnrollment) navigate("/enroll", { replace: true });
  }, [selectedEnrollment, navigate]);

  // Lazy-load the plan catalog when Step 3 becomes reachable (after the
  // account is created and the session is set in submitAccount).
  useEffect(() => {
    if (stepIdx < 2) return;
    if (plans.length || plansFailed) return;
    api.get("/billing/plans")
      .then((r) => {
        const loaded = sortPlans(r.data);
        setPlans(loaded);
        setPlansFailed(!loaded.length);
      })
      .catch(() => setPlansFailed(true));
  }, [stepIdx, plans.length, plansFailed]);

  const updateForm = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const updateProfile = (k, v) => setProfile((p) => ({ ...p, [k]: v }));

  // Every FD-30 profile type collects phone, country, state, and consent; the
  // four FD-06 roles did already.
  const requiresDecidedFields = REQUIRED_PATH_ROLES.has(form.role) || !!profileType;

  // What step 1 still needs, in the order the page asks for it.
  const missingAccountFields = useMemo(() => [
    form.first_name.trim().length < 1 && "first name",
    form.last_name.trim().length < 1 && "last name",
    !/\S+@\S+\.\S+/.test(form.email) && "a valid email",
    requiresDecidedFields && form.phone.trim().length < 7 && "phone",
    requiresDecidedFields && form.country.trim().length < 2 && "country",
    requiresDecidedFields && form.state.trim().length < 2 && "state or province",
    needsBirthdate && !form.birthdate && "date of birth",
    form.password.length < 8 && "a password of at least 8 characters",
    form.password.length >= 8 && !passwordConfirm && "your password a second time",
  ].filter(Boolean), [form, passwordConfirm, needsBirthdate, requiresDecidedFields]);
  const passwordsDiffer = !!passwordConfirm && passwordConfirm !== form.password;

  const missingProfileFields = useMemo(
    () => profileFields.filter((f) => profileFieldMissing(f, profile)),
    [profileFields, profile],
  );
  const consentComplete = form.accept_terms && form.accept_privacy;

  const submitAccount = async () => {
    setErr("");
    setSubmitting(true);
    try {
      const payload = {
        email: form.email.trim().toLowerCase(),
        password: form.password,
        full_name: `${form.first_name.trim()} ${form.last_name.trim()}`.trim(),
        role: form.role,
        phone: form.phone.trim() || null,
        location: form.location || null,
        country: form.country.trim() || null,
        state: form.state.trim() || null,
        accept_terms: form.accept_terms,
        accept_privacy: form.accept_privacy,
        // #1587: the versions shown beside the two boxes; the server checks them and records them.
        terms_version: TERMS_VERSION,
        privacy_version: PRIVACY_VERSION,
        // Persist the intended plan at account creation so email verification
        // can return paid self-signups to My Membership instead of dropping them
        // into a completed-service state before Stripe Checkout.
        tier: tier || "free",
        profile,
        enrollment_path: profileType ? profileType.enrollmentPath : enrollmentContext?.id || null,
        profile_type: profileType?.id || null,
        birthdate: form.birthdate || null,
      };
      const { data } = await api.post("/auth/signup", payload);
      created.current = true;
      setUnconfirmed(null);
      forgetKept();
      if (data.pending_verification) {
        // Email-verification enforcement is ON — no session yet.
        navigate(`/login?verify_email=${encodeURIComponent(payload.email)}`);
        return data;
      }
      tokens.set({ token: data.token, refresh_token: data.refresh_token });
      setSession(data.user);
      setPaymentRequired(data.user?.payment_required === true);
      return data;
    } catch (e) {
      const detail = e?.response?.data?.detail;
      if (detail?.code === "legal_versions_changed" && pageAhead(serverVersionsOf(detail))) {
        // #1587: this page is newer than the server, so nothing was created and nothing here can help; the boxes stay.
        setErr(nativeShell ? LEGAL_VERSIONS_AHEAD_IN_APP : LEGAL_VERSIONS_AHEAD_ON_WEB);
        setErrNext(null);
        setAhead({ server: serverVersionsOf(detail) });   // on the web, kept for a reload (it may come back later)
        throw e;
      }
      if (detail?.code === "legal_versions_changed") {
        // #1587: the documents shown aren't the current ones (IDENTITY_FEATURES=account_terms), so nothing was created.
        // Both boxes are cleared and, with Create Account, shut while this page is loaded (up to 15 minutes).
        refusedHere = { server: serverVersionsOf(detail), at: Date.now() };
        setRefused(refusedHere);
        setUnconfirmed(null);
        setForm((f) => ({ ...f, accept_terms: false, accept_privacy: false }));
        throw e;
      }
      setErr(describeSignupError(detail));
      const next = detail?.next;
      setErrNext(next && typeof next.path === "string" && next.path.startsWith("/signup?")
        ? { ...next, forErr: describeSignupError(detail) } : null);
      // The catalog read can fail; the server still asks for the date, so show the field when it says so.
      if (Array.isArray(detail?.missing) && detail.missing.includes("birthdate")) setBirthdateRequired(true);
      throw e;
    } finally {
      setSubmitting(false);
    }
  };

  const launchCheckout = async () => {
    setErr("");
    // Custom-contract tiers route to sales (no Stripe checkout).
    const selected = plans.find((p) => p.tier_code === tier);
    if (selected?.contact_sales) {
      window.location.assign(CONTACT_SALES_MAILTO);
      return;
    }
    // FD-2026-09-11-03: inside the native shell a priced tier is bought
    // through store billing on the membership page, never through a web
    // checkout. Free tiers finalize locally on both surfaces.
    if (nativeShell && !LOCAL_FREE_TIERS.has(tier)) {
      await refreshMe();
      navigate(`/billing/subscription?store_tier=${encodeURIComponent(tier)}`);
      return;
    }
    // Phase 15.G — all catalog tiers now flow
    // through the unified /api/subscriptions/checkout endpoint. Free
    // short-circuits server-side ({url: null}) so we route to /dashboard
    // directly. Paid tiers receive a Stripe Checkout URL and we navigate.
    setSubmitting(true);
    try {
      if (LOCAL_FREE_TIERS.has(tier)) {
        await api.post("/subscriptions/checkout", {
          plan_tier_code: tier,
          billing_cycle: "monthly",
          origin_url: window.location.origin,
        });
        await refreshMe();
        navigate("/dashboard");
        return;
      }
      const selectedPlan = plans.find((p) => p.tier_code === tier);
      // Phase 15.C — pick the safest cycle: prefer the user's selection, but
      // fall back to whichever cycle is actually checkoutable. The Step 3 UI
      // already disables the CTA when neither cycle is checkoutable, so by
      // the time we get here at least one is guaranteed.
      const cycleToUse = checkoutCycle(selectedPlan, signupCycle);
      const { data } = await api.post("/subscriptions/checkout", {
        plan_tier_code: tier,
        billing_cycle: cycleToUse,
        origin_url: window.location.origin,
      });
      if (data.url) {
        window.location.href = data.url;
        return;
      }
      navigate("/dashboard");
    } catch (e) {
      // A refusal's detail is a sentence, or {code, message} (the checkout-in-flight 409s): an object rendered as
      // a child would take the page down.
      const detail = e?.response?.data?.detail;
      setErr((typeof detail === "string" && detail) || (typeof detail?.message === "string" && detail.message) || "Could not start checkout.");
    } finally {
      setSubmitting(false);
    }
  };

  const finalizeFreeRefreshed = async () => {
    setSubmitting(true);
    try {
      // Phase 15.G — finalize on the unified endpoint instead of the
      // sunset /membership/checkout (now returns 410).
      await api.post("/subscriptions/checkout", {
        plan_tier_code: "free",
        billing_cycle: "monthly",
        origin_url: window.location.origin,
      });
      await refreshMe();
      navigate("/dashboard");
    } catch (e) {
      setErr("Could not finalize free plan.");
    } finally {
      setSubmitting(false);
    }
  };

  // ----- Step actions -----
  const nextStep = async () => {
    setErr("");
    if (stepIdx === 0) {
      if (missingAccountFields.length) {
        setErr(`Please complete: ${missingAccountFields.join(", ")}.`);
        return;
      }
      if (passwordsDiffer) {
        setErr("The two passwords don't match. Use the eye buttons to check what you typed.");
        return;
      }
      if (ageRefusal) return; // the date field says why and where to go
      setKeptNote(null);    // #1587: the password is typed again
      setStepIdx(1);
    } else if (stepIdx === 1) {
      // FD-06: the decided paths must complete their profile fields and
      // consent before the account exists. The account is created here, on
      // the transition into Step 3, so the membership step can call
      // authenticated endpoints (checkout requires auth).
      if (missingProfileFields.length) {
        setErr(`Please complete: ${missingProfileFields.map((f) => f.label).join(", ")}.`);
        return;
      }
      if (!consentComplete) {
        setErr("Please agree to the Terms of Service and the Privacy Policy to continue.");
        return;
      }
      try {
        await submitAccount();
      } catch {
        return;
      }
      setStepIdx(2);
    }
  };

  // Riders keep the lighter path: profile is optional and can be skipped.
  const skipProfile = async () => {
    setErr("");
    if (!consentComplete) {
      setErr("Please agree to the Terms of Service and the Privacy Policy to continue.");
      return;
    }
    setProfile({});
    try {
      await submitAccount();
    } catch {
      return;
    }
    setStepIdx(2);
  };

  const back = () => setStepIdx((i) => Math.max(0, i - 1));

  return (
    <AccountShell testId="signup-page" logo={false} width="max-w-5xl" link={{ to: "/", label: "← Back to Home", testId: "signup-back-landing" }}>
      <main className="w-full max-w-2xl mx-auto px-6 pb-20">
        {/* Primary Logo: reassurance at the point where people hand over
            account details. The header's compact lockup is dropped rather than
            kept alongside it, so the page carries a single mark. */}
        <div className="mb-10 flex justify-center">
          <Logo variant="stacked" align="center" size={132} wordmarkSize={32} taglineSize={16} />
        </div>
        {/* Step indicator. On a phone each label sits under its number: side
            by side, the three made the page wider than the screen. */}
        <div className="flex items-center justify-between mb-10" data-testid="signup-step-indicator">
          {STEPS.map((label, i) => (
            <React.Fragment key={label}>
              <div className="flex flex-col sm:flex-row items-center gap-1.5 sm:gap-3">
                <div
                  className={`w-7 h-7 rounded-full flex items-center justify-center text-[15px] font-medium border ${
                    i < stepIdx
                      ? "bg-equine-lilac text-equine-charcoal border-equine-lilac"
                      : i === stepIdx
                      ? "border-2 border-equine-charcoal text-equine-charcoal font-semibold"
                      : "border-equine-charcoal/60 text-equine-charcoal"
                  }`}
                >
                  {i < stepIdx ? <Check className="w-3.5 h-3.5" /> : i + 1}
                </div>
                <div className={`text-[15px] ${i === stepIdx ? "font-semibold" : ""} text-equine-charcoal`}>
                  {label}
                </div>
              </div>
              {i < STEPS.length - 1 && <div className="flex-1 h-px bg-equine-charcoal/30 mx-2 sm:mx-3 self-start mt-3.5 sm:self-center sm:mt-0" />}
            </React.Fragment>
          ))}
        </div>

        <AccountCard className="p-6 sm:p-8 md:p-10">
          {/* Step 1 — account basics */}
          {stepIdx === 0 && (
            <div data-testid="signup-step-account">
              <div className="text-[15px] font-semibold text-equine-ink mb-3">Step 1 of 3</div>
              <h2 className="font-display text-3xl md:text-4xl font-medium text-equine-ink mb-2">Create Your Account</h2>
              <p className="text-equine-inkMuted text-[15px] mb-8">A few basics — you can finish your profile later.</p>
              {keptNote && (
                <div
                  className="mb-6 rounded-xl border border-equine-lilac bg-equine-black p-4 text-[15px] text-equine-ink"
                  role="status"
                  data-testid="signup-kept-note"
                >
                  {keptNote === "current" ? SIGNUP_KEPT_NOTE : SIGNUP_KEPT_PASSWORD_NOTE}
                </div>
              )}
              {enrollmentContext && (
                <div
                  className="mb-6 rounded-xl border border-equine-lilac bg-equine-black p-4"
                  data-testid="signup-enrollment-context"
                >
                  <div className="text-[15px] font-semibold text-equine-ink mb-1">
                    You&apos;re Signing Up As
                  </div>
                  <div className="flex items-start justify-between gap-4">
                    <div>
                      <div className="font-display text-xl text-equine-ink">{enrollmentContext.label}</div>
                      <div className="mt-1 text-[15px] text-equine-inkMuted leading-relaxed">
                        {enrollmentContext.summary}
                      </div>
                      {enrollmentContext.limitedAccess && (
                        <div
                          className="mt-2 text-[15px] font-semibold text-equine-ink"
                          data-testid="signup-limited-trial-note"
                        >
                          Seven-Day Limited Trial
                        </div>
                      )}
                    </div>
                    <Link
                      to="/enroll"
                      className="text-[15px] text-equine-ink underline underline-offset-4 hover:no-underline whitespace-nowrap"
                      data-testid="signup-change-enrollment"
                    >
                      Change
                    </Link>
                  </div>
                </div>
              )}

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <Field label="First name" required>
                  <input
                    value={form.first_name}
                    onChange={(e) => updateForm("first_name", e.target.value)}
                    className={inputCls}
                    data-testid="signup-first-name"
                    autoComplete="given-name"
                    placeholder="Jane"
                  />
                </Field>
                <Field label="Last name" required>
                  <input
                    value={form.last_name}
                    onChange={(e) => updateForm("last_name", e.target.value)}
                    className={inputCls}
                    data-testid="signup-last-name"
                    autoComplete="family-name"
                    placeholder="Doe"
                  />
                </Field>
                <Field label="Email" required>
                  <input
                    type="email"
                    value={form.email}
                    onChange={(e) => updateForm("email", e.target.value)}
                    className={inputCls}
                    data-testid="signup-email"
                    autoComplete="email"
                    placeholder="you@your-barn.com"
                  />
                </Field>
                <Field label="Phone" required={requiresDecidedFields}>
                  <input
                    type="tel"
                    value={form.phone}
                    onChange={(e) => updateForm("phone", e.target.value)}
                    className={inputCls}
                    data-testid="signup-phone"
                    autoComplete="tel"
                    placeholder={requiresDecidedFields ? "Mobile or business phone" : "Optional"}
                  />
                </Field>
                <Field label="City">
                  <input
                    value={form.location}
                    onChange={(e) => updateForm("location", e.target.value)}
                    className={inputCls}
                    data-testid="signup-location"
                    autoComplete="address-level2"
                    placeholder="Optional"
                  />
                </Field>
                <Field label="Country" required={requiresDecidedFields}>
                  <select
                    value={form.country}
                    onChange={(e) => { updateForm("country", e.target.value); updateForm("state", ""); }}
                    className={inputCls}
                    data-testid="signup-country"
                    autoComplete="country-name"
                  >
                    {COUNTRY_OPTIONS.map((c) => (
                      <option key={c} value={c}>{c}</option>
                    ))}
                  </select>
                </Field>
                <Field label={form.country === "Canada" ? "Province or territory" : "State or province"} required={requiresDecidedFields}>
                  {REGION_OPTIONS_BY_COUNTRY[form.country] ? (
                    <select
                      value={form.state}
                      onChange={(e) => updateForm("state", e.target.value)}
                      className={inputCls}
                      data-testid="signup-state"
                      autoComplete="address-level1"
                    >
                      <option value="">Choose…</option>
                      {REGION_OPTIONS_BY_COUNTRY[form.country].map((r) => (
                        <option key={r} value={r}>{r}</option>
                      ))}
                    </select>
                  ) : (
                    <input
                      value={form.state}
                      onChange={(e) => updateForm("state", e.target.value)}
                      className={inputCls}
                      data-testid="signup-state"
                      autoComplete="address-level1"
                      placeholder="State, province or region"
                    />
                  )}
                </Field>
                {needsBirthdate && (
                  <Field label="Date of birth" required full>
                    <input
                      type="date"
                      value={form.birthdate}
                      onChange={(e) => updateForm("birthdate", e.target.value)}
                      className={inputCls}
                      data-testid="signup-birthdate"
                    />
                    {ageRefusal && (
                      <div className="mt-2 text-[15px]" role="alert" data-testid="signup-age-refusal">
                        <div className="text-equine-ink">{ageRefusal}</div>
                        <a href={GUARDIAN_SIGNUP.path} className="mt-1 inline-block text-equine-ink underline" data-testid="signup-age-refusal-next">{GUARDIAN_SIGNUP.label}</a>
                      </div>
                    )}
                    <div className="mt-1 text-[15px] text-equine-inkMuted" data-testid="signup-birthdate-hint">
                      {birthdateRequired
                        ? "Every account gives a date of birth. You sign up yourself only when you are 18 or over; anyone younger joins through a parent or guardian."
                        : "Riders sign up directly only when over 18; younger riders join through a parent or guardian."}
                    </div>
                  </Field>
                )}
                {/* The pair keeps a row of its own, whatever number of fields comes before it. */}
                <div className="md:col-span-2 grid grid-cols-1 md:grid-cols-2 gap-4">
                  <Field label="Password" required htmlFor="signup-password">
                    <PasswordInput
                      id="signup-password"
                      value={form.password}
                      onChange={(e) => updateForm("password", e.target.value)}
                      className={inputCls}
                      data-testid="signup-password"
                      autoComplete="new-password"
                      placeholder="At least 8 characters"
                    />
                  </Field>
                  <Field label="Confirm password" required htmlFor="signup-password-confirm">
                    <PasswordInput
                      id="signup-password-confirm"
                      name="confirmed password"
                      value={passwordConfirm}
                      onChange={(e) => setPasswordConfirm(e.target.value)}
                      className={inputCls}
                      data-testid="signup-password-confirm"
                      autoComplete="new-password"
                      placeholder="Type it again"
                      aria-invalid={passwordsDiffer}
                      aria-describedby={passwordsDiffer ? "signup-password-mismatch" : undefined}
                    />
                    {passwordsDiffer && (
                      <div id="signup-password-mismatch" className="mt-2 text-[15px] text-equine-ink" data-testid="signup-password-mismatch">
                        The two passwords don&apos;t match yet.
                      </div>
                    )}
                  </Field>
                </div>
              </div>

              {/* The card above names the path; this one stands in when a link's role has no path of its own. */}
              {!enrollmentContext && role && (
                <div className="mt-8" data-testid="signup-role-grid">
                  <div className="text-[15px] font-semibold text-equine-ink mb-3">Selected Path</div>
                  <div className="text-left p-4 rounded-xl border border-equine-charcoal bg-equine-lilacMist" data-testid={`signup-role-${role.id}`}>
                    <div className="flex items-start justify-between gap-2">
                      <div className="font-display text-lg text-equine-ink">{role.label}</div>
                      {role.pending && (
                        <span className="text-[15px] text-equine-ink bg-equine-surface border border-equine-lilac px-1.5 py-0.5 rounded-full whitespace-nowrap">
                          Review
                        </span>
                      )}
                    </div>
                    <div className="text-[15px] text-equine-ink mt-1 leading-relaxed">{role.blurb}</div>
                    <Link to="/enroll" className="mt-3 inline-flex text-[15px] text-equine-ink underline underline-offset-4 hover:no-underline"
                      data-testid="signup-change-role-path">
                      Choose Another Path
                    </Link>
                  </div>
                </div>
              )}

              <SignupError err={shownErr} next={shownNext} />

              <div className="mt-8 flex items-center justify-between">
                <Link to="/login" className="text-[15px] text-equine-inkMuted hover:text-equine-ink" data-testid="signup-have-account">
                  Already a member? Sign in
                </Link>
                <button
                  onClick={nextStep}
                  disabled={!!ageRefusal || submitting}
                  className={`${BUTTON_PRIMARY} disabled:opacity-40 disabled:cursor-not-allowed px-6 py-3 text-[15px]`}
                  data-testid="signup-step-next"
                >
                  {submitting ? "Creating…" : "Continue"} <ArrowRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          )}

          {/* Step 2 — profile */}
          {stepIdx === 1 && (
            <div data-testid="signup-step-profile">
              <div className="flex items-center justify-between mb-3">
                <div className="text-[15px] font-semibold text-equine-ink">Step 2 of 3</div>
                {!requiresDecidedFields && !enrollmentContext?.limitedAccess && (
                  <button
                    onClick={skipProfile}
                    disabled={submitting || !!refused}
                    className="text-[15px] text-equine-ink underline underline-offset-4 hover:no-underline disabled:opacity-40 disabled:cursor-not-allowed"
                    data-testid="signup-skip-profile"
                  >
                    Skip & Complete Later
                  </button>
                )}
              </div>
              <h2 className="font-display text-3xl md:text-4xl font-medium text-equine-ink mb-2">
                {PROFILE_HEADINGS[profileType?.id] || PROFILE_HEADINGS[form.role]}
              </h2>
              <p className="text-equine-inkMuted text-[15px] mb-8">
                {requiresDecidedFields || enrollmentContext?.limitedAccess
                  ? "Fields marked * are required to open your account; everything else can wait."
                  : "Optional — fill out anything you want now, the rest can wait."}
              </p>

              <div className="space-y-4">
                {profileFields.map((f) => (
                  <Field key={f.name} label={f.label} required={isFieldRequired(f, profile)} full>
                    {f.kind === "services" ? (
                      <div className="space-y-2" data-testid="signup-facility-services">
                        {FACILITY_SERVICES.map((o) => {
                          const chosen = profile.facility_services || [];
                          const on = chosen.includes(o.key);
                          const toggle = () => updateProfile("facility_services", on ? chosen.filter((k) => k !== o.key) : [...chosen, o.key]);
                          const disciplinesKey = `lesson_disciplines_${LESSON_SUFFIX(o.key)}`;
                          return (
                            <div key={o.key}>
                              <label className="flex items-center gap-3 text-[15px] text-equine-ink cursor-pointer">
                                <input type="checkbox" checked={on} onChange={toggle} data-testid={`signup-facility-service-${o.key}`} />
                                {o.label}
                              </label>
                              {on && o.asksDisciplines && (
                                <input
                                  value={profile[disciplinesKey] || ""}
                                  onChange={(e) => updateProfile(disciplinesKey, e.target.value)}
                                  className={`${inputCls} mt-1`}
                                  placeholder="List the disciplines taught, comma-separated"
                                  data-testid={`signup-profile-${disciplinesKey}`}
                                />
                              )}
                              {on && o.asksDetail && (
                                <input
                                  value={profile.facility_services_other || ""}
                                  onChange={(e) => updateProfile("facility_services_other", e.target.value)}
                                  className={`${inputCls} mt-1`}
                                  placeholder="Describe the other service"
                                  data-testid="signup-profile-facility_services_other"
                                />
                              )}
                            </div>
                          );
                        })}
                      </div>
                    ) : f.options ? (
                      <select
                        value={profile[f.name] || ""}
                        onChange={(e) => updateProfile(f.name, e.target.value)}
                        className={inputCls}
                        data-testid={`signup-profile-${f.name}`}
                      >
                        <option value="">Choose…</option>
                        {f.options.map(([value, label]) => (
                          <option key={value} value={value}>{label}</option>
                        ))}
                      </select>
                    ) : f.textarea ? (
                      <textarea
                        rows={3}
                        value={profile[f.name] || ""}
                        onChange={(e) => updateProfile(f.name, e.target.value)}
                        className={inputCls}
                        data-testid={`signup-profile-${f.name}`}
                        placeholder={f.placeholder}
                      />
                    ) : (
                      <input
                        type={f.type || "text"}
                        inputMode={f.type === "number" ? "numeric" : undefined}
                        min={f.min}
                        max={f.max}
                        value={profile[f.name] || ""}
                        onChange={(e) => updateProfile(f.name, e.target.value)}
                        className={inputCls}
                        data-testid={`signup-profile-${f.name}`}
                        placeholder={f.placeholder}
                      />
                    )}
                  </Field>
                ))}
              </div>

              <div className="mt-8 space-y-3" data-testid="signup-consent">
                <label className="flex items-start gap-3 text-[15px] text-equine-ink cursor-pointer">
                  <input
                    type="checkbox"
                    checked={form.accept_terms}
                    disabled={!!refused}
                    onChange={(e) => updateForm("accept_terms", e.target.checked)}
                    className="mt-0.5"
                    data-testid="signup-accept-terms"
                  />
                  <span>
                    I agree to the EquineSync{" "}
                    <Link to="/terms" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline" data-testid="signup-terms-link">
                      Terms of Service
                    </Link>
                    {" "}(version {TERMS_VERSION}).<span className="text-equine-ink ml-1">*</span>
                  </span>
                </label>
                <label className="flex items-start gap-3 text-[15px] text-equine-ink cursor-pointer">
                  <input
                    type="checkbox"
                    checked={form.accept_privacy}
                    disabled={!!refused}
                    onChange={(e) => updateForm("accept_privacy", e.target.checked)}
                    className="mt-0.5"
                    data-testid="signup-accept-privacy"
                  />
                  <span>
                    I agree to the EquineSync{" "}
                    <Link to="/privacy" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline" data-testid="signup-privacy-link">
                      Privacy Policy
                    </Link>
                    {" "}(version {PRIVACY_VERSION}).<span className="text-equine-ink ml-1">*</span>
                  </span>
                </label>
              </div>

              <SignupError err={shownErr} next={shownNext} />

              <div className="mt-8 flex items-center justify-between">
                <button onClick={back} className="text-[15px] text-equine-inkMuted hover:text-equine-ink inline-flex items-center gap-2" data-testid="signup-step-back">
                  <ArrowLeft className="w-4 h-4" /> Back
                </button>
                <button
                  onClick={nextStep}
                  disabled={submitting || !!refused}
                  className={`${BUTTON_PRIMARY} disabled:opacity-40 disabled:cursor-not-allowed px-6 py-3 text-[15px]`}
                  data-testid="signup-step-next"
                >
                  {submitting ? "Creating…" : "Create Account"} <ArrowRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          )}

          {/* Step 3 — limited trial confirmation */}
          {stepIdx === 2 && enrollmentContext?.limitedAccess && (
            <div data-testid="signup-step-limited-trial">
              <div className="text-[15px] font-semibold text-equine-ink mb-3">Step 3 of 3</div>
              <h2 className="font-display text-3xl md:text-4xl font-medium text-equine-ink mb-2">
                Start Your Seven-Day Limited Trial
              </h2>
              <p className="text-equine-inkMuted text-[15px] mb-8 leading-relaxed">
                If you gave us a facility, trainer or provider contact, we&apos;ll use it to confirm your connection.
                Barn staff join through an invitation from their barn.
              </p>

              <div className="rounded-xl border border-equine-lilac bg-equine-black p-4">
                <div className="text-[15px] font-semibold text-equine-ink mb-2">
                  What's Included in Your Trial
                </div>
                <div className="text-[15px] text-equine-inkMuted leading-relaxed">
                  This starts as a limited seven-day account with a one-horse cap, not a barn owner,
                  manager, trainer, or service-provider workspace. Your records stay readable after it ends.
                </div>
              </div>

              <SignupError err={shownErr} next={shownNext} />

              <div className="mt-8 flex items-center justify-between flex-wrap gap-4">
                <div className="text-[15px] text-equine-inkMuted" data-testid="signup-account-created">Your account is created.</div>
                <button
                  onClick={finalizeFreeRefreshed}
                  disabled={submitting}
                  className={`${BUTTON_PRIMARY} px-7 py-3 text-[15px]`}
                  data-testid="signup-finish-limited-trial"
                >
                  {submitting ? "Finishing…" : "Continue With Limited Access"} <ArrowRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          )}

          {/* Step 3 — membership + Stripe (Phase 15.C) */}
          {stepIdx === 2 && !enrollmentContext?.limitedAccess && (
            <div data-testid="signup-step-membership">
              <div className="text-[15px] font-semibold text-equine-ink mb-3">Step 3 of 3</div>
              <div className="flex items-end justify-between flex-wrap gap-4 mb-3">
                <h2 className="font-display text-3xl md:text-4xl font-medium text-equine-ink">Choose Your Plan</h2>
                {/* Monthly / Annual toggle — only meaningful for paid tiers */}
                <div
                  className="inline-flex bg-equine-black border border-equine-lilac rounded-full p-0.5"
                  data-testid="signup-cycle-toggle"
                  role="tablist"
                  aria-label="Billing cycle"
                >
                  {(availableCycles(plans).length ? availableCycles(plans) : ["monthly", "annual"]).map((c) => (
                    <button
                      key={c}
                      type="button"
                      onClick={() => setSignupCycle(c)}
                      data-testid={`signup-cycle-${c}`}
                      className={`px-4 py-1.5 text-[15px] rounded-full transition-colors ${
                        signupCycle === c
                          ? "bg-equine-lilac text-equine-charcoal"
                          : "text-equine-inkMuted hover:text-equine-ink"
                      }`}
                    >
                      {CYCLE_LABEL[c]}
                    </button>
                  ))}
                </div>
              </div>
              <p className="text-equine-inkMuted text-[15px] mb-8">
                Your first paid subscription includes a <span className="text-equine-ink font-semibold">14-day free trial</span>;
                a provider who joined through an invite upgrades without one. Cancel from your account anytime. Invited Client
                accounts are included in the subscription their barn or trainer pays.
              </p>
              {paymentRequired && !nativeShell && !selectedPlanForTier?.contact_sales && (
                <p className="text-equine-ink text-[15px] -mt-5 mb-8" data-testid="signup-card-before-access">
                  You will be asked for a card at checkout before you can use EquineSync. It is not charged until the
                  14-day trial ends.
                </p>
              )}
              {/* Terms 4.8 (#1594): a paid plan bought here on the web says that it renews and how to cancel. The
                  cycle named is the one the checkout will bill, by the rule launchCheckout sends. */}
              {termsShown && (
                <PurchaseTerms cycle={checkoutCycle(selectedPlanForTier, signupCycle)} id={purchaseTermsId} testid="signup-purchase-terms"
                  className="text-equine-ink text-[15px] -mt-5 mb-8" linkClassName="underline text-equine-ink" />
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4" data-testid="signup-plan-grid">
                {plans.length === 0 && (
                  plansFailed ? (
                    <div className="col-span-full text-equine-ink text-[15px]" role="alert" data-testid="signup-plan-failed">
                      We couldn&apos;t load the plans. Your account is created, so nothing is lost.{" "}
                      <button type="button" onClick={() => setPlansFailed(false)} className="text-equine-ink underline" data-testid="signup-plan-retry">
                        Try Again
                      </button>
                    </div>
                  ) : (
                    <div className="col-span-full text-equine-inkMuted text-[15px]" data-testid="signup-plan-empty">
                      Loading plans…
                    </div>
                  )
                )}
                {shownPlans.map((p) => {
                  const selected = tier === p.tier_code;
                  const isFree = LOCAL_FREE_TIERS.has(p.tier_code) || p.monthly_price_cents === 0;
                  const isContactSales = !!p.contact_sales;
                  const featureRows = buildPlanFeatureRows(p);
                  // A plan that does not price the chosen cycle shows monthly.
                  const cardCycle = effectiveCycle(p, signupCycle);
                  const priceCents = priceCentsForCycle(p, cardCycle);
                  const savings = cycleSavingsPct(p, cardCycle);
                  return (
                    <button
                      key={p.tier_code}
                      type="button"
                      onClick={() => setTier(p.tier_code)}
                      className={`text-left p-5 rounded-xl border transition-all flex flex-col ${
                        selected
                          ? "border-equine-charcoal ring-1 ring-equine-charcoal bg-equine-black"
                          : "border-equine-lilac/60 bg-equine-surface hover:border-equine-charcoal"
                      }`}
                      data-testid={`signup-tier-${p.tier_code}`}
                    >
                      <div className="flex items-baseline justify-between gap-2">
                        <div className="font-display text-xl text-equine-ink capitalize">{p.name || p.tier_code}</div>
                      </div>
                      <div className="mt-2 text-equine-ink font-display text-2xl">
                        {isContactSales ? (
                          "Let's talk"
                        ) : isFree ? (
                          <>$0<span className="text-[15px] text-equine-inkMuted font-sans"> /mo</span></>
                        ) : (
                          <>
                            {formatCents(priceCents)}
                            <span className="text-[15px] text-equine-inkMuted font-sans">
                              {` ${CYCLE_SUFFIX[cardCycle]}`}
                            </span>
                          </>
                        )}
                      </div>
                      {cardCycle !== "monthly" && savings != null && !isContactSales && !isFree && (
                        <div className="mt-1 text-[15px] font-semibold text-equine-ink" data-testid={`signup-savings-${p.tier_code}`}>
                          Save {savings}%
                        </div>
                      )}
                      <div className="text-[15px] text-equine-inkMuted mt-2 leading-relaxed flex-1">{p.description}</div>
                      {featureRows.length > 0 && (
                        <div className="mt-3 text-[15px] text-equine-inkMuted space-y-1">
                          {featureRows.map((row) => (
                            <div key={row} className="flex items-center gap-1.5"><Check className="w-3 h-3 text-equine-ink" /> {row}</div>
                          ))}
                        </div>
                      )}
                    </button>
                  );
                })}
              </div>

              <SignupError err={shownErr} next={shownNext} />

              <div className="mt-8 flex items-center justify-between flex-wrap gap-4">
                <div className="text-[15px] text-equine-inkMuted" data-testid="signup-account-created">Your account is created.</div>
                {LOCAL_FREE_TIERS.has(tier) ? (
                  <button
                    onClick={launchCheckout}
                    disabled={submitting}
                    className={`${BUTTON_PRIMARY} px-7 py-3 text-[15px]`}
                    data-testid="signup-finish-free"
                  >
                    {submitting ? "Finishing…" : tier === "service_provider_free" ? "Start With Invited Access" : "Start With Free"} <ArrowRight className="w-4 h-4" />
                  </button>
                ) : selectedPlanForTier?.contact_sales ? (
                  <a
                    href={CONTACT_SALES_MAILTO}
                    className={`${BUTTON_PRIMARY} px-7 py-3 text-[15px]`}
                    data-testid="signup-contact-sales"
                  >
                    Contact Sales <ArrowRight className="w-4 h-4" />
                  </a>
                ) : (() => {
                  // Phase 15.C — gate the paid CTA on Stripe price-ID readiness
                  // (has_monthly / has_six_month / has_annual from
                  // /api/billing/plans). When no cycle has a price ID, the
                  // backend would 500 on /api/subscriptions/checkout; surface a
                  // "Billing Setup Pending" message instead. When the chosen
                  // cycle is unavailable we fall back to the first that is.
                  const selectedPlan = plans.find((p) => p.tier_code === tier);
                  // In the shell the store sells the tier; Stripe price ids do not gate it.
                  const cycleOk = nativeShell || isPlanCheckoutable(selectedPlan, signupCycle);
                  const noCycles = !nativeShell && selectedPlan && !selectedPlan.contact_sales && !isPlanCheckoutable(selectedPlan);
                  const otherCycle = firstAvailableCycle(selectedPlan);
                  const otherOk = !!otherCycle && otherCycle !== signupCycle;
                  return (
                    <div className="flex flex-col items-end gap-2">
                      <button
                        onClick={launchCheckout}
                        disabled={submitting || !tier || noCycles || (!cycleOk && !otherOk)}
                        className={`${BUTTON_PRIMARY} disabled:opacity-40 disabled:cursor-not-allowed px-7 py-3 text-[15px]`}
                        data-testid="signup-start-trial"
                        aria-describedby={termsShown ? purchaseTermsId : undefined}
                      >
                        {submitting ? "Starting…" : noCycles ? "Billing Setup Pending" : nativeShell ? "Choose Your Plan" : "Start 14-Day Free Trial"}
                        {!noCycles && <ArrowRight className="w-4 h-4" />}
                      </button>
                      {noCycles && (
                        <div
                          data-testid="signup-billing-setup-pending"
                          className="text-equine-ink text-[15px] text-right max-w-[280px]"
                        >
                          Stripe pricing for {selectedPlan?.name || tier} is being configured.
                          Pick a different plan or contact support to subscribe.
                        </div>
                      )}
                      {!noCycles && !cycleOk && otherOk && (
                        <div
                          data-testid="signup-cycle-fallback-hint"
                          className="text-equine-inkMuted text-[15px] text-right max-w-[280px]"
                        >
                          {CYCLE_LABEL[signupCycle]} pricing for {selectedPlan?.name || tier} isn&apos;t available yet —
                          we&apos;ll start you on the {CYCLE_SENTENCE[otherCycle]} cycle instead.
                        </div>
                      )}
                    </div>
                  );
                })()}
              </div>
            </div>
          )}
        </AccountCard>
      </main>
    </AccountShell>
  );
}

const inputCls = "input-field";

// A field with a button inside names its input with htmlFor, so the label doesn't take in the button's words too.
function Field({ label, required, full, htmlFor, children }) {
  const Box = htmlFor ? "div" : "label";
  const Name = htmlFor ? "label" : "span";
  return (
    <Box className={`block ${full ? "md:col-span-2" : ""}`}>
      <Name htmlFor={htmlFor} className="block text-[15px] font-medium text-equine-ink mb-1.5">
        {label}
        {required && <span className="text-equine-ink ml-1">*</span>}
      </Name>
      {children}
    </Box>
  );
}
