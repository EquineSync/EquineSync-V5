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
