export const ADMIN_ROLES = ["admin", "barn_owner", "barn_manager"];
export const STAFF_ROLES = ["admin", "barn_manager", "trainer", "groom", "working_student"];
export const CARE_PARTNER_ROLES = ["veterinarian", "farrier"];
export const OWNER_ROLES = ["horse_owner", "parent"];
// Shared with the existing explicit care route guards. These are navigation
// eligibility rules; current record access is still decided by the APIs.
export const OWNER_HORSE_ROLES = ["horse_owner"];
// A rider who owns a horse has the list too; the server decides which horses are theirs, and the menu shows only then.
export const OWNER_HORSE_LIST_ROLES = [...OWNER_HORSE_ROLES, "rider"];
export const CARE_WORKFLOW_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
// Marketplace-only roles — these accounts are self-signup. They get a session
// but no privileged scope; `role_status` (`active` | `pending_review`) gates
// any future admin elevation. Listed here for completeness/visibility only.
export const MARKETPLACE_ROLES = ["horse_owner", "rider", "trainer", "barn_owner", "service_provider"];

// Phase 15.C — mirror of the backend `barn:manage` capability (see
// /app/backend/core/permissions.py CAPABILITIES["barn:manage"]). Used to gate
// the Subscription Billing portal route + sidebar link. Stay in lockstep with
// the backend; if the backend extends `barn:manage`, extend this set too.
export const BARN_MANAGE_ROLES = [...ADMIN_ROLES];
// Roles that can hold a plan of their own (backend routes/subscriptions.SELF_SERVICE_ROLE_TIERS). Each reaches the
// My Membership page for their own plan and Stripe's portal for it; only management sees the barn's plan there.
export const OWN_PLAN_ROLES = ["horse_owner", "trainer", "service_provider", "veterinarian", "farrier", "rider"];
export const SUBSCRIPTION_BILLING_ROLES = [...BARN_MANAGE_ROLES, ...OWN_PLAN_ROLES];

export const ROLE_GROUPS = {
  admin: ADMIN_ROLES,
  staff: STAFF_ROLES,
  care: [...STAFF_ROLES, ...CARE_PARTNER_ROLES],
  financial: ADMIN_ROLES,
  training: STAFF_ROLES,
  communication: STAFF_ROLES,
  // Ordinary owner updates (create, review, publish, archive): barn management, a Barn Owner within their active barn
  // included (B12 ruling), and trainers. The review queue page, its menu entry and waiting count, and the horse's
  // Updates tab. The server decides each action (owner_update:* capabilities).
  ownerUpdates: ["admin", "barn_owner", "barn_manager", "trainer"],
  // Forms and signatures are management's work, so a facility owner's too. Its own group: `communication` opens more.
  documents: [...STAFF_ROLES, "barn_owner"],
  operations: STAFF_ROLES,
  locationShare: [...STAFF_ROLES, ...OWNER_ROLES],
  // FF-18-R009: the facility board is also the barn owner's own.
  locationBoard: [...STAFF_ROLES, ...OWNER_ROLES, "barn_owner"],
  // FF-19-R009: so is the arena schedule (GET /arena-schedule-share already serves barn owners).
  arenaSchedule: [...STAFF_ROLES, ...OWNER_ROLES, "barn_owner"],
  // FF-25-R009: the barn's equipment is the barn owner's too (every API the page reads already admits them).
  equipment: [...STAFF_ROLES, "barn_owner"],
  stallMap: [...STAFF_ROLES, "barn_owner"],
  // C72 turnout requests: barn management, trainers and the owner side (a minor owner may hold the rider role);
  // the server decides what each person sees and decides.
  turnoutRequests: ["admin", "barn_owner", "barn_manager", "trainer", ...OWNER_ROLES, "rider"],
  // C72 slice c: trainers and the people they invite (owners and guardians).
  trainerConnections: ["trainer", ...OWNER_ROLES],
  reporting: ["admin", "barn_manager", "trainer"],
  integrations: ADMIN_ROLES,
  ownerPortal: ["admin", "barn_manager", "trainer", ...OWNER_ROLES],
  // F-25-6: who has a lesson package buying surface.
  lessonPackageBuyers: ["admin", "barn_owner", "barn_manager", ...OWNER_ROLES],
  barnManage: BARN_MANAGE_ROLES,
  subscriptionBilling: SUBSCRIPTION_BILLING_ROLES,
  // Community help (founder decisions 4–5 Sep and 8 Sep 2026): members who
  // opt in (rider / owner / guardian) plus the staff who switch it on and
  // review it (admin / barn manager / trainer). Mirrors the backend's
  // MEMBER_ROLES | REVIEWER_ROLES in core/community_help.py.
  communityHelp: ["admin", "barn_owner", "barn_manager", "trainer", "rider", ...OWNER_ROLES],
};

export const canAccessRole = (user, roles) => {
  if (!roles || roles.length === 0) return true;
  return roles.includes(user?.role);
};

// Phase 15.C — frontend mirror of `require(user, "barn:manage")`. Returns
// true when the current user can reach the subscription billing portal /
// kick off a Stripe Checkout. Source of truth is the backend capability
// table; this helper exists so individual pages don't hard-code role names.
export const canManageBilling = (user) => canAccessRole(user, BARN_MANAGE_ROLES);
export const canAccessSubscriptionBilling = (user) => canAccessRole(user, SUBSCRIPTION_BILLING_ROLES);

// ----------------------------------------------------------------------
// Admin Portal — platform-level roles (Admin-1, Feb 2026)
// ----------------------------------------------------------------------
// Mirrors backend core/permissions.py::PLATFORM_ROLES. These live on
// user.platform_role and are SEPARATE from the barn-scoped user.role.
// Existing role="admin" users are NOT auto-elevated to platform admin.
export const PLATFORM_ROLES = [
  "super_admin",
  "platform_admin",
  "support_admin",
  "billing_admin",
  "read_only_auditor",
];

export const getPlatformRole = (user) =>
  String((user?.platform_role || "")).trim().toLowerCase();

export const isPlatformAdmin = (user) =>
  PLATFORM_ROLES.includes(getPlatformRole(user));

export const hasPlatformRole = (user, ...allowed) => {
  const pr = getPlatformRole(user);
  if (!pr || !PLATFORM_ROLES.includes(pr)) return false;
  if (!allowed.length) return true;
  return allowed.map((r) => String(r).toLowerCase()).includes(pr);
};

export const canAccessAdminPortal = (user) => isPlatformAdmin(user);

// Section → allowed platform_role values. **Mirrors backend
// admin_portal.SECTION_CAPABILITIES exactly.** Kept here only for
// sidebar gating; the backend is the source of truth and re-checks
// on every read.
//
// IMPORTANT: every change to this map MUST be made in lockstep with
// `backend/routes/admin_portal/portal.py::SECTION_CAPABILITIES`.
// The Admin-7B regression suite asserts the two maps stay aligned
// (see test_admin_portal_admin7b.py::test_frontend_section_caps_mirror_matches_backend).
export const ADMIN_SECTION_CAPS = {
  dashboard:     ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
  users:         ["super_admin", "platform_admin", "support_admin", "read_only_auditor"],
  platform_roles: ["super_admin", "read_only_auditor"],
  emergency_access: ["super_admin"],
  facilities:    ["super_admin", "platform_admin", "support_admin"],
  horses:        ["super_admin", "platform_admin", "support_admin"],
  approvals:     ["super_admin", "platform_admin"],
  credentials:   ["super_admin", "platform_admin", "support_admin"],
  subscriptions: ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
  billing:       ["super_admin", "platform_admin", "billing_admin", "read_only_auditor"],
  permissions:   ["super_admin", "platform_admin"],
  support:       ["super_admin", "platform_admin", "support_admin"],
  alerts:        ["super_admin", "platform_admin", "support_admin", "billing_admin"],
  reports:       ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
  integrations:  ["super_admin", "platform_admin", "billing_admin", "read_only_auditor"],
  settings:      ["super_admin", "platform_admin"],
  audit_logs:    ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
  assist:        ["super_admin", "platform_admin", "support_admin"],
  features:      ["super_admin", "platform_admin", "support_admin", "billing_admin", "read_only_auditor"],
  monitoring_proof: ["super_admin", "platform_admin"],
};

export const canSeeAdminSection = (user, sectionKey) => {
  const allowed = ADMIN_SECTION_CAPS[sectionKey];
  if (!allowed) return false;
  return allowed.includes(getPlatformRole(user));
};

// Admin-7B (locked Feb 2026) — reports CSV export is gated tighter
// than reports read. support_admin can SEE reports but cannot export.
// Mirrors backend portal.py::_REPORTS_CSV_ROLES.
export const ADMIN_REPORTS_CSV_ROLES = [
  "super_admin", "platform_admin", "billing_admin", "read_only_auditor",
];

export const canExportAdminReports = (user) =>
  ADMIN_REPORTS_CSV_ROLES.includes(getPlatformRole(user));

// The server's capability table (backend core/permissions.py CAPABILITIES) for actions the UI offers; a backend test
// keeps each entry equal to the server's. A capability delegated to the user counts, as it does on the server.
export const CAPABILITY_ROLES = {
  "incident:escalate": STAFF_ROLES,
  "incident:evidence": STAFF_ROLES,
  "incident:resolve": ["admin", "barn_manager", "trainer"],
  "care:acknowledge_miss": ["admin", "barn_owner", "barn_manager", "trainer"],
  "stall_rest:manage": ["admin", "barn_owner", "barn_manager", "trainer"],
  // Schedule Lesson on the Lessons page (POST /lessons). barn_owner opens the page but doesn't hold it.
  "training:write": ["admin", "barn_manager", "trainer"],
};
export const can = (user, capability) => Boolean(user && ((CAPABILITY_ROLES[capability] || []).includes(user.role)
  || (Array.isArray(user.delegated_capabilities) && user.delegated_capabilities.includes(capability))));
