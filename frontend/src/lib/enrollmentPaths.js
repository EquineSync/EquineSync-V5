// FD-2026-09-09-30 — the public sign-up profile types, in the founder's order.
// The backend (core/signup_profile_types.py) is the source of truth for the
// role each type creates, its posture, and its required fields; this file
// mirrors the list so the selector and the sign-up page can render it. The
// `GET /auth/signup/profile-types` catalog carries the same data.

const FACILITY_SERVICE_OPTIONS = [
  { key: "boarding", label: "Boarding" },
  { key: "training", label: "Training" },
  { key: "breeding", label: "Breeding" },
  { key: "riding_lessons_western", label: "Riding Lesson Provider (Western)", asksDisciplines: true },
  { key: "riding_lessons_english", label: "Riding Lesson Provider (English)", asksDisciplines: true },
  { key: "riding_lessons_combination", label: "Riding Lesson Provider (Combination)", asksDisciplines: true },
  { key: "other", label: "Other", asksDetail: true },
  { key: "combination", label: "Combination" },
];

export const FACILITY_SERVICES = FACILITY_SERVICE_OPTIONS;

// The facility contact a rider or guardian must give (founder ruling, 10 Sep).
export const FACILITY_CONTACT_FIELDS = [
  { name: "facility_name", label: "Facility name", required: true },
  { name: "facility_point_of_contact", label: "Name of the point of contact at the facility", required: true },
  { name: "facility_or_trainer_phone", label: "Facility or trainer phone number", required: true },
  { name: "facility_city", label: "Facility city", required: true },
  { name: "facility_state", label: "Facility state", required: true },
];

const path = (id, role) => `/signup?profile_type=${id}&role=${role}`;

export const PROFILE_TYPES = [
  {
    id: "horse_owner",
    label: "Horse Owner",
    audience: "Owners who want their horse's care, billing, and progress in one place",
    role: "horse_owner",
    enrollmentPath: "individual_horse_owner",
    signupPath: path("horse_owner", "horse_owner"),
    summary:
      "For owners whose barn is not using EquineSync, horses kept on private land, or family and informal care situations.",
    criticalData: ["Owner identity", "Horse basics", "Care location", "Emergency contact"],
    availabilityNote: "Start with individual owner tools; barn-connected features unlock when a facility relationship is confirmed.",
  },
  {
    id: "horse_trainer",
    label: "Horse Trainer",
    audience: "Independent trainers and training businesses",
    role: "trainer",
    enrollmentPath: "trainer",
    signupPath: path("horse_trainer", "trainer"),
    summary:
      "For trainers who need a reviewed profile, assigned-work visibility, and a governed path toward client, horse, and program workflows.",
    criticalData: ["Trainer identity", "Specialties", "Service area", "Business contact"],
    availabilityNote: "Trainer accounts begin with profile review and trainer intake tools; expanded workflows unlock as they are approved.",
    pending: true,
  },
  {
    id: "horse_trainer_lesson_program",
    label: "Horse Trainer with Rider Lesson Program",
    audience: "Trainers who also run a rider lesson program",
    role: "trainer",
    enrollmentPath: "trainer",
    signupPath: path("horse_trainer_lesson_program", "trainer"),
    summary: "For trainers who train horses and teach riders in a lesson program.",
    criticalData: ["Trainer identity", "Disciplines taught", "Service area", "Business contact"],
    availabilityNote: "Lesson program tools follow the trainer review posture.",
    pending: true,
  },
  {
    id: "equine_facility_owner",
    label: "Equine Facility Owner",
    audience: "Owners of boarding, training, breeding, or lesson facilities",
    role: "barn_owner",
    enrollmentPath: "barn_facility_owner",
    signupPath: path("equine_facility_owner", "barn_owner"),
    summary:
      "For barns, boarding facilities, training facilities, breeding operations, and lesson providers starting a workspace. Select every service you offer.",
    criticalData: ["Account lead", "Facility name", "Location", "Services offered", "Approximate capacity"],
    availabilityNote: "Create the workspace first, then invite your team and configure daily operations.",
    facilityServices: true,
    pending: true,
  },
  {
    id: "equine_facility_manager",
    label: "Equine Facility Manager",
    audience: "Barn managers and facility operators acting for an owner",
    role: "barn_owner",
    enrollmentPath: "barn_facility_owner",
    signupPath: path("equine_facility_manager", "barn_owner"),
    summary: "For barn managers who run a facility's daily operations. Select every service the facility offers.",
    criticalData: ["Account lead", "Facility name", "Location", "Services offered"],
    availabilityNote: "Create the workspace first, then invite the owner and your team.",
    facilityServices: true,
    pending: true,
  },
  {
    id: "veterinarian_equine_health_professional",
    label: "Veterinarian / Equine Health Professional",
    audience: "Vets and equine health professionals",
    role: "service_provider",
    enrollmentPath: "service_provider",
    signupPath: path("veterinarian_equine_health_professional", "service_provider"),
    summary: "For veterinary and equine health providers who need grant-scoped horse context and visit-note tools.",
    criticalData: ["Provider identity", "License", "Service area", "Business contact"],
    availabilityNote: "Provider accounts begin with profile review, then continue into grant-scoped horse context where approved.",
    pending: true,
  },
  {
    id: "farrier",
    label: "Farrier",
    audience: "Hoof-care providers",
    role: "service_provider",
    enrollmentPath: "service_provider",
    signupPath: path("farrier", "service_provider"),
    summary: "For farriers who need grant-scoped horse context, scheduling, and visit notes.",
    criticalData: ["Provider identity", "License", "Service area", "Business contact"],
    availabilityNote: "Provider accounts begin with profile review, then continue into grant-scoped horse context where approved.",
    pending: true,
  },
  {
    id: "bodyworker",
    label: "Bodyworker",
    audience: "Massage, chiropractic, and other bodywork providers",
    role: "service_provider",
    enrollmentPath: "service_provider",
    signupPath: path("bodyworker", "service_provider"),
    summary: "For bodyworkers who need grant-scoped horse context, scheduling, and visit notes.",
    criticalData: ["Provider identity", "Service area", "Business contact"],
    availabilityNote: "Provider accounts begin with profile review, then continue into grant-scoped horse context where approved.",
    pending: true,
  },
  {
    id: "other_equine_service_provider",
    label: "Other Equine Service Provider",
    audience: "Haulers, dentists, saddle fitters, nutritionists, and other care partners",
    role: "service_provider",
    enrollmentPath: "service_provider",
    signupPath: path("other_equine_service_provider", "service_provider"),
    summary: "For every other equine service; you will tell us the type.",
    criticalData: ["Provider identity", "Service type", "Service area", "Business contact"],
    availabilityNote: "Provider accounts begin with profile review, then continue into grant-scoped horse context where approved.",
    pending: true,
  },
  {
    id: "rider_lesson_participant",
    label: "Rider / Lesson Program Participant (Over 18)",
    audience: "Adult riders and lesson participants at a facility",
    role: "rider",
    enrollmentPath: "limited_trial_rider",
    signupPath: path("rider_lesson_participant", "rider"),
    summary:
      "For riders over 18 who take lessons or ride at a facility. Starts as a limited seven-day trial while the facility connection is confirmed.",
    criticalData: ["Rider identity", "Date of birth", "Facility name and point of contact", "Facility or trainer phone", "Facility city and state"],
    availabilityNote: "Limited access until the facility confirms you; invite-based role access remains separate.",
    limitedAccess: true,
    facilityContact: true,
    requiresBirthdate: true,
  },
  {
    id: "parent_guardian_of_rider",
    label: "Parent / Guardian of Rider",
    audience: "Parents and guardians of riders at a facility",
    role: "parent",
    enrollmentPath: "limited_trial_guardian",
    signupPath: path("parent_guardian_of_rider", "parent"),
    summary:
      "For parents and guardians who follow a rider's lessons and care. Starts as a limited seven-day trial while the facility connection is confirmed.",
    criticalData: ["Guardian identity", "Facility name and point of contact", "Facility or trainer phone", "Facility city and state"],
    availabilityNote: "Limited access until the facility confirms you; invite-based role access remains separate.",
    limitedAccess: true,
    facilityContact: true,
  },
  {
    id: "prospective_horse_owner",
    label: "Prospective Horse Owner",
    audience: "People looking to own a horse",
    role: "horse_owner",
    enrollmentPath: "limited_trial_prospective_owner",
    signupPath: path("prospective_horse_owner", "horse_owner"),
    summary: "For buyers and lessees-to-be who want to follow a horse they are considering. Starts as a limited seven-day trial.",
    criticalData: ["Your identity", "What you are looking for"],
    availabilityNote: "A seller or owner can grant you a ledger view once you have an account.",
    limitedAccess: true,
  },
  {
    id: "other",
    label: "Other",
    audience: "Anyone whose connection to horses is not listed above",
    role: "horse_owner",
    enrollmentPath: "limited_trial_other",
    signupPath: path("other", "horse_owner"),
    summary: "Tell us how you are connected to horses; we will guide the right account from there. Starts as a limited seven-day trial.",
    criticalData: ["Your identity", "Your connection to horses"],
    availabilityNote: "Limited access while we work out the right account for you.",
    limitedAccess: true,
  },
];

// The selector lists every profile type, in order.
export const ENROLLMENT_PATHS = PROFILE_TYPES;

// Staff without an invite keep the FD-02 limited individual-owner fallback.
// Riders and guardians have their own public profile types above.
export const LIMITED_INDIVIDUAL_OWNER_TRIAL = {
  id: "limited_individual_owner_trial",
  label: "Limited Individual Owner Trial",
  audience: "Staff without an invite",
  role: "horse_owner",
  enrollmentPath: "limited_individual_owner_trial",
  signupPath: "/signup?enrollment=limited_individual_owner_trial&role=horse_owner&trial=limited",
  summary:
    "For staff who do not have an invite yet and can provide contact information for their boarding facility, trainer, or equine provider.",
  criticalData: ["Personal contact", "Horse basics", "Facility or trainer contact", "Provider relationship"],
  availabilityNote: "Limited access helps confirm the right facility connection without opening invite-only role permissions.",
  limitedAccess: true,
};

export const LEASEE_INVITE_RULE = {
  id: "leasee_invite_rule",
  summary:
    "Leasee access should be invite-only from the horse owner or the horse's assigned trainer, while the owner keeps oversight access.",
  availabilityNote: "Leasee access remains invite-only so owner oversight and facility permissions stay clear.",
};

export const PROFILE_TYPE_BY_ID = PROFILE_TYPES.reduce((memo, type) => {
  memo[type.id] = type;
  return memo;
}, {});

export const ENROLLMENT_PATH_BY_ID = PROFILE_TYPE_BY_ID;

export const ENROLLMENT_CONTEXT_BY_ID = {
  ...PROFILE_TYPE_BY_ID,
  [LIMITED_INDIVIDUAL_OWNER_TRIAL.id]: LIMITED_INDIVIDUAL_OWNER_TRIAL,
};

// The first profile type that creates each role, for role-only links.
export const ENROLLMENT_PATH_BY_ROLE = PROFILE_TYPES.reduce((memo, type) => {
  if (!memo[type.role]) memo[type.role] = type;
  return memo;
}, {});
