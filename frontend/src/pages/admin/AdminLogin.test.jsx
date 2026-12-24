// P01-C (ADM-003 part 1): the admin sign-in completes the MFA challenge and honours a safe internal redirect.
// The page passes remember_device=false. Since P01-D (D-03) the server ignores a saved device token for a
// platform role; these page tests do not exercise the device token at all.
// P01-D (R-465-05): a platform user whose privileged session the server refused is not bounced back to the
// portal; the form stays, and submitting ends the refused sign-in before signing in again.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ ...jest.requireActual("react-router-dom"), useNavigate: () => mockNavigate }));
// One mutable context object: tests set `user` / `loading` on it, and the
// mocked login / verifyMfa set `user` the way the real AuthContext does.
const mockAuth = { login: jest.fn(), verifyMfa: jest.fn(), logout: jest.fn(), user: null, loading: false };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => mockAuth }));
const mockLogin = mockAuth.login;
const mockVerifyMfa = mockAuth.verifyMfa;
const auth = mockAuth;
import AdminLogin, { safeRedirectTarget, ADMIN_HOME } from "./AdminLogin";

const PLATFORM = { id: "u-sup", email: "sup@equinesync.test", role: "horse_owner", platform_role: "support_admin" };
const CUSTOMER = { id: "u-cust", email: "cust@example.test", role: "horse_owner" };

function httpError(status, detail) {
  const e = new Error(String(status));
  e.response = { status, data: { detail } };
  return e;
}

function renderAt(path = "/admin/portal/login") {
  return render(<MemoryRouter initialEntries={[path]}><AdminLogin /></MemoryRouter>);
}

function fillCredentials() {
  fireEvent.change(screen.getByTestId("admin-login-email"), { target: { value: "sup@equinesync.test" } });
  fireEvent.change(screen.getByTestId("admin-login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
}

beforeEach(() => {
  jest.clearAllMocks();
  auth.user = null;
  auth.loading = false;
  auth.logout.mockResolvedValue(true);
});

// ---------------------------------------------------------------------------
// Sign-in without a second factor
// ---------------------------------------------------------------------------

test("a platform admin without MFA signs in and lands on the dashboard", async () => {
  mockLogin.mockImplementation(async () => { auth.user = PLATFORM; return PLATFORM; });
  renderAt();
  fillCredentials();
  await waitFor(() => expect(mockLogin).toHaveBeenCalledWith("sup@equinesync.test", "securepass1"));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(ADMIN_HOME, { replace: true }));
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

test("a wrong password shows the server's message and does not navigate", async () => {
  mockLogin.mockRejectedValue(httpError(401, "Invalid credentials"));
  renderAt();
  fillCredentials();
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent("Invalid credentials");
  expect(mockNavigate).not.toHaveBeenCalled();
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  expect(screen.getByTestId("admin-login-submit")).not.toBeDisabled();
});

// ---------------------------------------------------------------------------
// The MFA challenge
// ---------------------------------------------------------------------------

test("a challenge turns the form into the code step; the code completes sign-in and honours the redirect", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  mockVerifyMfa.mockImplementation(async () => { auth.user = PLATFORM; return PLATFORM; });
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fsupport");
  fillCredentials();
  expect(await screen.findByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-login-email")).toBeNull();
  expect(screen.getByTestId("admin-login-submit")).toBeDisabled();
  expect(screen.getByTestId("admin-login-submit")).toHaveTextContent("Verify code");
  expect(mockNavigate).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: " 123456 " } });
  expect(screen.getByTestId("admin-login-submit")).not.toBeDisabled();
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal-1", "123456", false));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/support", { replace: true }));
});

test("the admin surface never offers to remember the device", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  renderAt();
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  expect(screen.queryByTestId("admin-login-mfa-remember")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("a wrong code shows the message and stays on the code step", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  mockVerifyMfa.mockRejectedValue(httpError(401, "That code did not match"));
  renderAt();
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "000000" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent("That code did not match");
  expect(screen.getByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(mockNavigate).not.toHaveBeenCalled();
});

test.each([
  [401, "Sign in again"],
  [423, "Too many codes tried. Sign in again."],
])("a %s %s response returns to the credentials step", async (status, detail) => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  mockVerifyMfa.mockRejectedValue(httpError(status, detail));
  renderAt();
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "111111" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent(detail);
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
  expect(mockNavigate).not.toHaveBeenCalled();
});

test("start over abandons the challenge", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  renderAt();
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

// ---------------------------------------------------------------------------
// R-415-01: Start over is unavailable while a verification is in flight
// ---------------------------------------------------------------------------

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

async function reachPendingVerification() {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  const d = deferred();
  mockVerifyMfa.mockReturnValue(d.promise);
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fsupport");
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal-1", "123456", false));
  return d;
}

test("while verification is pending, Start over is disabled and a click keeps the code step", async () => {
  const d = await reachPendingVerification();
  expect(screen.getByTestId("admin-login-submit")).toBeDisabled();
  expect(screen.getByTestId("admin-login-submit")).toHaveTextContent("Signing in…");
  expect(screen.getByTestId("admin-login-mfa-back")).toBeDisabled();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));
  expect(screen.getByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-login-email")).toBeNull();
  expect(mockNavigate).not.toHaveBeenCalled();
  d.resolve(PLATFORM);
});

test("a delayed success after the pending period still lands on the safe redirect", async () => {
  const d = await reachPendingVerification();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));   // ignored while pending
  expect(screen.getByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-login-email")).toBeNull();
  auth.user = PLATFORM;
  d.resolve(PLATFORM);
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/support", { replace: true }));
  expect(mockNavigate).toHaveBeenCalledTimes(1);
});

test("a retryable failure re-enables the controls and Start over then works", async () => {
  const d = await reachPendingVerification();
  d.reject(httpError(401, "That code did not match"));
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent("That code did not match");
  expect(screen.getByTestId("admin-login-mfa-back")).not.toBeDisabled();
  expect(screen.getByTestId("admin-login-submit")).not.toBeDisabled();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-login-error")).toBeNull();
  expect(mockNavigate).not.toHaveBeenCalled();
});

test("Start over is enabled before any verification is sent", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  renderAt();
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  expect(screen.getByTestId("admin-login-mfa-back")).not.toBeDisabled();
});

// ---------------------------------------------------------------------------
// Access restriction preserved
// ---------------------------------------------------------------------------

test("a customer account that completes the challenge is shown forbidden, not the portal", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  mockVerifyMfa.mockImplementation(async () => { auth.user = CUSTOMER; return CUSTOMER; });
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fsupport");
  fillCredentials();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalled());
  expect(await screen.findByTestId("admin-forbidden")).toBeInTheDocument();
  expect(mockNavigate).not.toHaveBeenCalled();
});

test("a signed-in customer sees forbidden without any sign-in call", () => {
  auth.user = CUSTOMER;
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fdashboard");
  expect(screen.getByTestId("admin-forbidden")).toBeInTheDocument();
  expect(mockLogin).not.toHaveBeenCalled();
  expect(mockNavigate).not.toHaveBeenCalled();
});

test("an already signed-in platform admin is bounced to the safe redirect", async () => {
  auth.user = PLATFORM;
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Faudit-logs");
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/audit-logs", { replace: true }));
});

test("while the session is still loading nothing is decided", () => {
  auth.user = null;
  auth.loading = true;
  renderAt();
  expect(mockNavigate).not.toHaveBeenCalled();
  expect(screen.queryByTestId("admin-forbidden")).toBeNull();
});

// ---------------------------------------------------------------------------
// Safe internal redirects
// ---------------------------------------------------------------------------

test.each([
  ["/admin/portal/support", "/admin/portal/support"],
  ["/admin/portal/audit-logs/", "/admin/portal/audit-logs"],
  ["/admin/portal/users/u_1", "/admin/portal/users/u_1"],
  [null, ADMIN_HOME],
  ["", ADMIN_HOME],
  ["/admin/portal/login", ADMIN_HOME],
  ["/admin/portal", ADMIN_HOME],
  ["/login", ADMIN_HOME],
  ["/dashboard/owner", ADMIN_HOME],
  ["https://evil.example/admin/portal/support", ADMIN_HOME],
  ["//evil.example/admin/portal/support", ADMIN_HOME],
  ["/admin/portal/../login", ADMIN_HOME],
  ["/admin/portal/support?x=1", ADMIN_HOME],
  ["/admin/portal/support#frag", ADMIN_HOME],
  ["javascript:alert(1)", ADMIN_HOME],
  ["/admin/portal/support\\evil", ADMIN_HOME],
  ["/admin/portal/sup port", ADMIN_HOME],
  [" /admin/portal/support", ADMIN_HOME],
])("safeRedirectTarget(%p) → %s", (raw, expected) => {
  expect(safeRedirectTarget(raw)).toBe(expected);
});

test("an external redirect in the URL is ignored after sign-in", async () => {
  mockLogin.mockImplementation(async () => { auth.user = PLATFORM; return PLATFORM; });
  renderAt("/admin/portal/login?redirect=https%3A%2F%2Fevil.example%2Fx");
  fillCredentials();
  await waitFor(() => expect(mockLogin).toHaveBeenCalled());
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(ADMIN_HOME, { replace: true }));
  expect(mockNavigate).not.toHaveBeenCalledWith(expect.stringContaining("evil"), expect.anything());
});

// ---------------------------------------------------------------------------
// A refused privileged session (P01-D, R-465-05)
// ---------------------------------------------------------------------------

test.each(["expired_idle", "revoked", "mfa_not_proven", "enrolment_required", "no_session"])(
  "a signed-in platform user whose session is %s sees the form instead of being bounced; submitting ends that sign-in first", async (code) => {
  auth.user = { ...PLATFORM, privileged_session: { ok: false, code } };
  const order = [];
  auth.logout.mockImplementation(async () => { order.push("logout"); auth.user = null; return true; });
  mockLogin.mockImplementation(async () => { order.push("login"); return { mfa_required: true, challenge: "chal-2" }; });
  mockVerifyMfa.mockImplementation(async () => { order.push("verify"); auth.user = { ...PLATFORM, privileged_session: { ok: true, code: null } }; return auth.user; });
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fusers");
  expect(screen.getByTestId("admin-login-form")).toBeInTheDocument();
  expect(screen.getByTestId("admin-login-reauth")).toHaveAttribute("data-code", code);
  expect(mockNavigate).not.toHaveBeenCalled();
  fillCredentials();
  await waitFor(() => expect(mockLogin).toHaveBeenCalledWith("sup@equinesync.test", "securepass1"));
  expect(order).toEqual(["logout", "login"]);
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "222222" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal-2", "222222", false));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/users", { replace: true }));
});

test("a refused sign-out keeps the form up with the reason and does not sign in", async () => {
  auth.user = { ...PLATFORM, privileged_session: { ok: false, code: "expired_idle" } };
  auth.logout.mockResolvedValue(false);
  renderAt();
  fillCredentials();
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent("could not be ended yet");
  expect(mockLogin).not.toHaveBeenCalled();
  expect(mockNavigate).not.toHaveBeenCalled();
});

test("a platform user on an ok privileged session is still sent on to the portal", async () => {
  auth.user = { ...PLATFORM, privileged_session: { ok: true, code: null } };
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fusers");
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/users", { replace: true }));
  expect(screen.queryByTestId("admin-login-reauth")).toBeNull();
  expect(auth.logout).not.toHaveBeenCalled();
});

// Sitting 15: a password manager fills the box marked "username", as on the main sign-in page. This box was
// marked "email", and on /admin/portal/login both boxes stayed empty.
test("the work email box is the username box a password manager fills, as on the main sign-in page", () => {
  renderAt();
  expect(screen.getByTestId("admin-login-email")).toHaveAttribute("autocomplete", "username");
  expect(screen.getByTestId("admin-login-password")).toHaveAttribute("autocomplete", "current-password");
});
