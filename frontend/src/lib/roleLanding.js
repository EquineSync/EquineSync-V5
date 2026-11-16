import { canManageBilling, isPlatformAdmin, canAccessRole, OWNER_HORSE_LIST_ROLES, OWNER_HORSE_ROLES, CARE_WORKFLOW_ROLES } from "./permissions";
import { isMinorAccount } from "./billingAccess";
import { activeBarn } from "./api";
import { safeLoginReturnPath } from "./loginReturn";
export { safeLoginReturnPath } from "./loginReturn";

// FD-2026-10-05-50 follow-up (13 Oct 2026): a platform admin lands on the
// platform dashboard only while no barn has been chosen in the switcher. Once
// they pick a barn they land there, in the role that membership gives them;
// the platform dashboard stays one click away in the navigation.
export const platformDashboardFirst = (user) => isPlatformAdmin(user) && !activeBarn.get();

export const SETUP_ROUTE = "/setup/facility";
export const LEGACY_SETUP_ROUTE = "/onboarding";
export const BARN_ACCESS_ROUTE = "/barn-access";
// A public signup starts in a private workspace until it creates or joins a barn.
export const needsBarnAccess = (user) => user?.workspace === "private";

export const ROLE_HOME_PATHS = {
  rider: "/role-home/rider",
  guardian: "/role-home/guardian",
  owner: "/role-home/owner",
  barnOwner: "/role-home/barn-owner",
  trainer: "/role-home/trainer",
  manager: "/role-home/manager",
  staff: "/role-home/staff",
  facilityAdmin: "/dashboard",
  platformAdmin: "/admin/portal/dashboard",
};

export const DASHBOARD_PATHS = {
  facility: "/dashboard/facility",
  manager: "/dashboard/manager",
  staff: "/dashboard/staff",
  trainer: "/dashboard/trainer",
  owner: "/dashboard/owner",
  guardian: "/dashboard/guardian",
  rider: "/dashboard/rider",
  serviceProvider: "/dashboard/service-provider",
  platformAdmin: "/admin/portal/dashboard",
};

export const ROLE_INTAKE_PATHS = {
  rider: "/role-intake/rider",
  guardian: "/role-intake/guardian",
  owner: "/role-intake/owner",
  barnOwner: "/role-intake/barn-owner",
  trainer: "/role-intake/trainer",
  manager: "/role-intake/manager",
  staff: "/role-intake/staff",
};

// FF-01-R010 (slice 4): the role(s) each /role-home/:profile and
// /role-intake/:profile page serves, matching the intake APIs' own gates.
// Any other role is sent to its own landing, never shown another role's home.
export const ROLE_PROFILE_ROLES = {
  rider: ["rider"],
  guardian: ["parent"],
  owner: ["horse_owner"],
  "barn-owner": ["barn_owner"],
  trainer: ["trainer"],
  manager: ["barn_manager"],
  staff: ["groom", "working_student"],
};

export const isRoleProfileFor = (user, profile) =>
  (ROLE_PROFILE_ROLES[profile] || []).includes(String(user?.role || "").toLowerCase());

export const SETUP_READINESS_ROLES = ["admin", "barn_owner", "barn_manager"];
export const SETUP_ELIGIBLE_ROLES = ["admin", "barn_owner", "barn_manager"];
export const SERVICE_PROVIDER_ROLES = ["service_provider", "veterinarian", "farrier"];

export const isFacilitySetupVisible = (user) => {
  if (!user || isPlatformAdmin(user)) return false;
  return SETUP_READINESS_ROLES.includes(String(user.role || "").toLowerCase());
};

export const isFacilitySetupEligible = (user) => {
  if (!user || isPlatformAdmin(user)) return false;
  return SETUP_ELIGIBLE_ROLES.includes(String(user.role || "").toLowerCase());
};

export const shouldRouteToFacilitySetup = (user) => {
  if (!isFacilitySetupEligible(user)) return false;
  return user.onboarding_completed === false || user.facility_setup_complete === false;
};

export const ownerHorsePath = (user) => {
  const horseId =
    user?.primary_horse_id ||
    user?.horse_id ||
    user?.linked_horse_id ||
    user?.owner_horse_id;
  return horseId ? `/owner/horses/${horseId}` : ROLE_INTAKE_PATHS.owner;
};

export const isRoleIntakeComplete = (user) =>
  user?.role_intake_completed === true ||
  user?.intake_completed === true ||
  user?.profile_completed === true;

// Founder, 10 Nov 2026: payment info before access. The server works out payment_required from the workspace's
// subscription (core/paywall_gate.py). The user row's "pending_payment" is never updated after checkout, so it no
// longer routes here: a paying owner would be sent to billing at every sign-in.
export const shouldRouteToSubscriptionBilling = (user) => {
  if (user?.payment_required === true) return true;
  const role = String(user?.role || "").toLowerCase();
  const status = String(user?.subscription_status || "").toLowerCase();
  const plan = String(user?.subscription_plan_code || user?.membership_tier || "").toLowerCase();

  return (
    role === "horse_owner" &&
    ["individual_owner", "private_owner_plus"].includes(plan) &&
    ["incomplete", "incomplete_expired", "past_due", "unpaid"].includes(status)
  );
};

export const resolveDashboardPath = (user) => {
  if (!user) return "/login";
  if (platformDashboardFirst(user)) return DASHBOARD_PATHS.platformAdmin;

  const role = String(user.role || "").toLowerCase();

  if (role === "admin" || role === "barn_owner") return DASHBOARD_PATHS.facility;
  if (role === "barn_manager") return DASHBOARD_PATHS.manager;
  if (role === "trainer") return DASHBOARD_PATHS.trainer;
  if (role === "groom" || role === "working_student") return DASHBOARD_PATHS.staff;
  if (role === "horse_owner") return DASHBOARD_PATHS.owner;
  if (role === "parent") return DASHBOARD_PATHS.guardian;
  if (role === "rider") return DASHBOARD_PATHS.rider;
  if (SERVICE_PROVIDER_ROLES.includes(role)) return DASHBOARD_PATHS.serviceProvider;

  return "/settings";
};

export const resolveRoleIntakePath = (user) => {
  const role = String(user?.role || "").toLowerCase();

  if (role === "trainer") return ROLE_INTAKE_PATHS.trainer;
  if (role === "barn_manager") return ROLE_INTAKE_PATHS.manager;
  if (role === "groom" || role === "working_student") return ROLE_INTAKE_PATHS.staff;
  if (role === "horse_owner") return ROLE_INTAKE_PATHS.owner;
  if (role === "parent") return ROLE_INTAKE_PATHS.guardian;
  if (role === "rider") return ROLE_INTAKE_PATHS.rider;

  return resolveDashboardPath(user);
};

export const legacyIntakePathFor = (requestedPath) => {
  const legacy = {
    "/intake/facility-founder": ROLE_INTAKE_PATHS.barnOwner,
    "/intake/manager": ROLE_INTAKE_PATHS.manager,
    "/intake/staff": ROLE_INTAKE_PATHS.staff,
    "/intake/trainer": ROLE_INTAKE_PATHS.trainer,
    "/intake/owner": ROLE_INTAKE_PATHS.owner,
    "/intake/guardian": ROLE_INTAKE_PATHS.guardian,
    "/intake/rider": ROLE_INTAKE_PATHS.rider,
  };
  return legacy[requestedPath] || null;
};

export const resolvePostLoginPath = (user) => {
  if (!user) return "/login";
  if (platformDashboardFirst(user)) return DASHBOARD_PATHS.platformAdmin;

  const role = String(user.role || "").toLowerCase();

  if (shouldRouteToSubscriptionBilling(user)) return "/billing/subscription";

  // FD-2026-10-02-44: a signup that runs a barn has none until it creates one
  // or is accepted into one. A trainer finishes their profile first.
  if (needsBarnAccess(user) && (role === "barn_owner" || (role === "trainer" && isRoleIntakeComplete(user)))) {
    return BARN_ACCESS_ROUTE;
  }

  if (SETUP_ELIGIBLE_ROLES.includes(role)) {
    return shouldRouteToFacilitySetup(user) ? SETUP_ROUTE : resolveDashboardPath(user);
  }

  if (SERVICE_PROVIDER_ROLES.includes(role)) return DASHBOARD_PATHS.serviceProvider;

  if (["trainer", "groom", "working_student", "horse_owner", "parent", "rider"].includes(role)) {
    return isRoleIntakeComplete(user) ? resolveDashboardPath(user) : resolveRoleIntakePath(user);
  }

  return resolveDashboardPath(user);
};

export const resolveLoginReturnPath = (user, requestedPath) => {
  const landing = resolvePostLoginPath(user);
  const target = safeLoginReturnPath(requestedPath);
  const roleStatus = String(user?.role_status || "").toLowerCase();
  const pendingMarketplace = user?.signup_source === "marketplace" && !roleStatus &&
    ["trainer", "barn_owner", "service_provider"].includes(user?.role);
  // Existing intake, guardian setup, subscription and facility gates take
  // precedence. This destination never grants a role, membership or payer right.
  if (!user || !target || isPlatformAdmin(user) ||
      (roleStatus && roleStatus !== "active") || pendingMarketplace ||
      landing !== resolveDashboardPath(user)) return landing;
  const pathname = decodeURIComponent(new URL(target, "https://equinesync.invalid").pathname).replace(/\/+$/, "").toLowerCase();
  // An old login entry can belong to another role. Reuse existing dashboard
  // and issuer-management rules without treating all /billing/* as staff-only:
  // personal invoice receipts retain their own current-record API checks.
  if (Object.values(DASHBOARD_PATHS).includes(pathname) && pathname !== resolveDashboardPath(user)) return landing;
  if (["/billing", "/billing/connect/complete", "/billing/connect/refresh"].includes(pathname) &&
      (!canManageBilling(user) || isMinorAccount(user))) return landing;
  // A login entry may have been retained by a different account. Use the
  // same explicit role lists as these route guards, never sidebar visibility.
  // Authorized deep links keep their original query, fragment and record IDs.
  const careRoles = pathname === "/my-horses" ? OWNER_HORSE_LIST_ROLES : /^\/my-horses(?:\/|$)/.test(pathname) ? OWNER_HORSE_ROLES
    : ["/health", "/stall-rest", "/rehab", "/medications", "/turnout", "/feed", "/incidents"].includes(pathname) ? CARE_WORKFLOW_ROLES : null;
  if (careRoles && !canAccessRole(user, careRoles)) return landing;
  return target;
};

export const safeRedirectPath = (user, requestedPath) => {
  if (!requestedPath || !requestedPath.startsWith("/") || requestedPath.startsWith("//")) {
    return resolvePostLoginPath(user);
  }
  if (isPlatformAdmin(user)) {
    return requestedPath.startsWith("/admin/portal")
      ? requestedPath
      : ROLE_HOME_PATHS.platformAdmin;
  }
  if (requestedPath.startsWith("/admin/portal")) return resolvePostLoginPath(user);
  if (requestedPath === LEGACY_SETUP_ROUTE) {
    return isFacilitySetupVisible(user) ? SETUP_ROUTE : resolvePostLoginPath(user);
  }
  const legacyIntakePath = legacyIntakePathFor(requestedPath);
  if (legacyIntakePath) return legacyIntakePath;
  const isSetupPath = requestedPath === SETUP_ROUTE || requestedPath.startsWith(`${SETUP_ROUTE}/`);
  if (isSetupPath && !isFacilitySetupVisible(user)) {
    return resolvePostLoginPath(user);
  }
  return requestedPath;
};
