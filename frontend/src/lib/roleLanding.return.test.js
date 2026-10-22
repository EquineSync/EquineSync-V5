import { activeBarn } from "./api";
import { safeLoginReturnPath, resolveLoginReturnPath, resolvePostLoginPath } from "./roleLanding";

const owner = { id: "owner", role: "horse_owner", role_intake_completed: true, role_status: "active" };
const target = "/my-bills?invoice_id=inv%2Fopaque&facility_id=barn-a#invoice";
afterEach(() => activeBarn.clear());

test("an eligible owner keeps the exact local invoice query and fragment", () => {
  expect(safeLoginReturnPath(target)).toBe(target);
  expect(resolveLoginReturnPath(owner, target)).toBe(target);
});

test.each([
  null, {}, "https://outside.example/my-bills", "//outside.example/x", "/\\outside.example/x",
  "/%2foutside.example/x", "/%255coutside.example/x", "/%252foutside.example/x", "/%00bad",
  "/login", "/LOGIN?next=/my-bills", "/foo/../login", "/%6cogin", "/%256cogin", "/logout",
  "/signup?next=/my-bills", "/enroll", "/reset-password", "/verify-email", "/accept-invite",
  "/admin/portal/login", "/admin/portal/users", "/api/auth/login", "/static/index.html", "/",
  "/my-bills\n", "/bad%XX", "/" + "x".repeat(4096),
])("unsafe, non-application or authentication-loop target %j falls back", (value) => {
  expect(safeLoginReturnPath(value)).toBeNull();
  expect(resolveLoginReturnPath(owner, value)).toBe(resolvePostLoginPath(owner));
});

test.each([
  { id: "guardian", role: "parent", role_intake_completed: false },
  { id: "rider", role: "rider", role_intake_completed: false },
  { id: "manager", role: "barn_manager", facility_setup_complete: false },
  { id: "private-barn", role: "barn_owner", workspace: "private" },
  { ...owner, subscription_plan_code: "individual_owner", subscription_status: "pending_payment" },
  { id: "pending", role: "trainer", role_intake_completed: true, role_status: "pending_review" },
  { id: "rejected", role: "trainer", role_intake_completed: true, role_status: "rejected" },
  { id: "damaged-pending", role: "service_provider", signup_source: "marketplace" },
  { ...owner, platform_role: "super_admin" },
])("existing setup/review/platform landing takes precedence for $id", (user) => {
  expect(resolveLoginReturnPath(user, target)).toBe(resolvePostLoginPath(user));
});

test("completed guardian can return to an application route without acquiring payer authority", () => {
  expect(resolveLoginReturnPath({ id: "parent", role: "parent", role_intake_completed: true }, target)).toBe(target);
});

test.each(["/billing", "/billing/?group=horse", "/BILLING", "/%62illing", "/billing/connect/complete", "/billing/connect/refresh"])(
  "a newly signed-in payer does not inherit the previous issuer's %s destination", path => {
    expect(resolveLoginReturnPath(owner, path)).toBe("/dashboard/owner");
  },
);

test("issuer return uses existing management roles and minor exclusion without changing personal receipt targets", () => {
  const manager = { id: "manager", role: "barn_manager", facility_setup_complete: true };
  expect(resolveLoginReturnPath(manager, "/billing?group=horse")).toBe("/billing?group=horse");
  expect(resolveLoginReturnPath({ ...manager, minor_status: "minor_13_to_17" }, "/billing")).toBe("/dashboard/manager");
  expect(resolveLoginReturnPath(owner, "/billing/invoices/opaque?state=return#receipt")).toBe("/billing/invoices/opaque?state=return#receipt");
});

test.each([
  [owner, "/dashboard/facility", "/dashboard/owner"],
  [{ id: "manager", role: "barn_manager", facility_setup_complete: true }, "/dashboard/facility", "/dashboard/manager"],
  [{ id: "guardian", role: "parent", role_intake_completed: true }, "/dashboard/owner", "/dashboard/guardian"],
])("known dashboard return follows current role instead of the prior account's dashboard", (user, requested, expected) => {
  expect(resolveLoginReturnPath(user, requested)).toBe(expected);
  expect(resolveLoginReturnPath(user, `${expected}?panel=overview#top`)).toBe(`${expected}?panel=overview#top`);
});

test.each([
  [{ id: "manager", role: "barn_manager", facility_setup_complete: true }, "/my-horses/care?horse=opaque%2Fhorse#notes", "/dashboard/manager"],
  [owner, "/feed?view=today#instructions", "/dashboard/owner"],
])("signing in as a different role skips the previous role's care destination", (user, requested, expected) => {
  expect(resolveLoginReturnPath(user, requested)).toBe(expected);
});

test.each(["/health", "/stall-rest", "/rehab", "/medications", "/turnout", "/feed", "/incidents"])(
  "an owner does not inherit the staff care destination %s", path => {
    expect(resolveLoginReturnPath(owner, `${path}/?tab=current#details`)).toBe("/dashboard/owner");
  },
);

test.each(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"])(
  "a current %s keeps an authorized staff care destination even without a sidebar entry", role => {
    const user = { id: role, role, role_intake_completed: true, facility_setup_complete: true };
    const path = "/feed?horse=opaque%2Fhorse#instructions";
    expect(resolveLoginReturnPath(user, path)).toBe(path);
    expect(resolveLoginReturnPath(user, "/rehab?panel=current#details")).toBe("/rehab?panel=current#details");
    expect(resolveLoginReturnPath(user, "/my-horses/care")).toBe(resolvePostLoginPath(user));
  },
);

test.each(["parent", "rider", "service_provider", "veterinarian", "farrier"])(
  "a current %s cannot inherit either restricted care lane", role => {
    const user = { id: role, role, role_intake_completed: true };
    expect(resolveLoginReturnPath(user, "/feed")).toBe(resolvePostLoginPath(user));
    expect(resolveLoginReturnPath(user, "/my-horses/health/opaque%2Fhorse?panel=history#note")).toBe(resolvePostLoginPath(user));
  },
);

test.each([
  "/my-horses/care?horse=opaque%2Fhorse#history",
  "/my-horses/training/opaque%2Fhorse?range=this-month#notes",
  "/owner/horses/opaque%2Fhorse?panel=care#details",
])("the same eligible owner retains the exact authorized nested destination %s", path => {
  expect(resolveLoginReturnPath(owner, path)).toBe(path);
});

test("case and encoded route letters cannot carry another role's care destination through sign-in", () => {
  expect(resolveLoginReturnPath(owner, "/%66EED/?panel=current#notes")).toBe("/dashboard/owner");
  const manager = { id: "manager", role: "barn_manager", facility_setup_complete: true };
  expect(resolveLoginReturnPath(manager, "/MY-HORSES/care")).toBe("/dashboard/manager");
});
