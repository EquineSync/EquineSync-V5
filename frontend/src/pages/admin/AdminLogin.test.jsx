// P01-C (ADM-003 part 1): the admin sign-in completes the MFA challenge and honours a safe internal redirect.
// The code is asked for on its own page (AdminLoginVerify, /admin/portal/login/verify); the sign-in page hands it
// the challenge and the safe redirect in router state only.
// The page passes remember_device=false. Since P01-D (D-03) the server ignores a saved device token for a
// platform role; these page tests do not exercise the device token at all.
// P01-D (R-465-05): a platform user whose privileged session the server refused is not bounced back to the
// portal; the form stays, and submitting ends the refused sign-in before signing in again.
import React from "react";
import { cleanup, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";

const mockNavigate = jest.fn();
// Navigation is recorded; a test that sets mockFollowNavigation also follows it, so real history moves.
let mockFollowNavigation = false;
jest.mock("react-router-dom", () => {
  const actual = jest.requireActual("react-router-dom");
  return { ...actual, useNavigate: () => {
    const navigate = actual.useNavigate();
    return mockFollowNavigation ? (...args) => { mockNavigate(...args); return navigate(...args); } : mockNavigate;
  } };
});
// One mutable context object: tests set `user` / `loading` on it, and the
// mocked login / verifyMfa set `user` the way the real AuthContext does.
const mockAuth = { login: jest.fn(), verifyMfa: jest.fn(), logout: jest.fn(), user: null, loading: false };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => mockAuth }));
const mockLogin = mockAuth.login;
const mockVerifyMfa = mockAuth.verifyMfa;
const auth = mockAuth;
import AdminLogin, { safeRedirectTarget, ADMIN_HOME, ADMIN_LOGIN, ADMIN_LOGIN_VERIFY } from "./AdminLogin";
import AdminLoginVerify from "./AdminLoginVerify";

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
  mockFollowNavigation = false;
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
// The MFA challenge: the sign-in page hands it to the code page
// ---------------------------------------------------------------------------

test("a challenge sends the person to the code page with the challenge and the safe redirect in router state only", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  renderAt("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fsupport");
  fillCredentials();
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(ADMIN_LOGIN_VERIFY, {
    replace: true, state: { challenge: "chal-1", redirect: "/admin/portal/support" },
  }));
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate.mock.calls[0][0]).not.toContain("chal-1");
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

test("an unsafe redirect is handed to the code page as the dashboard", async () => {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  renderAt("/admin/portal/login?redirect=https%3A%2F%2Fevil.example%2Fx");
  fillCredentials();
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(ADMIN_LOGIN_VERIFY, {
    replace: true, state: { challenge: "chal-1", redirect: ADMIN_HOME },
  }));
});

test.each([
  ["Sign in again"],
  ["Too many codes tried. Sign in again."],
])("the sign-in page shows the code page's %p from router state", (notice) => {
  render(<MemoryRouter initialEntries={[{ pathname: "/admin/portal/login", state: { notice } }]}><AdminLogin /></MemoryRouter>);
  expect(screen.getByTestId("admin-login-error")).toHaveTextContent(notice);
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
});

test("any other text in router state is never shown on the sign-in page", () => {
  render(<MemoryRouter initialEntries={[{ pathname: "/admin/portal/login", state: { notice: "Enter your card number to continue" } }]}><AdminLogin /></MemoryRouter>);
  expect(screen.queryByTestId("admin-login-error")).toBeNull();
});

// ---------------------------------------------------------------------------
// The code page (/admin/portal/login/verify)
// ---------------------------------------------------------------------------

const HANDOVER = { challenge: "chal-1", redirect: "/admin/portal/support" };
const SIGN_IN_WITH_REDIRECT = "/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fsupport";

function renderVerify(state = HANDOVER) {
  return render(<MemoryRouter initialEntries={[{ pathname: ADMIN_LOGIN_VERIFY, state }]}><AdminLoginVerify /></MemoryRouter>);
}

// The code page takes the challenge out of its own history entry once read; that replace goes nowhere.
const destinations = () => mockNavigate.mock.calls.filter(([to]) => to !== ADMIN_LOGIN_VERIFY);

function enterCode(code) {
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: code } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
}

test("the code page asks only for the code; the code completes sign-in and honours the redirect", async () => {
  mockVerifyMfa.mockImplementation(async () => { auth.user = PLATFORM; return PLATFORM; });
  renderVerify();
  expect(screen.getByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Enter Your Code" })).toBeInTheDocument();
  expect(screen.queryByTestId("admin-login-email")).toBeNull();
  expect(screen.queryByTestId("admin-login-password")).toBeNull();
  expect(screen.getByTestId("admin-login-submit")).toBeDisabled();
  expect(screen.getByTestId("admin-login-submit")).toHaveTextContent("Verify code");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: " 123456 " } });
  expect(screen.getByTestId("admin-login-submit")).not.toBeDisabled();
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal-1", "123456", false));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/support", { replace: true }));
});

test("the code page keeps today's code-step words", () => {
  renderVerify();
  expect(screen.getByLabelText("Authenticator code")).toBe(screen.getByTestId("admin-login-mfa-code"));
  expect(screen.getByTestId("admin-login-mfa-code")).toHaveAttribute("placeholder", "6 digits, or a recovery code");
  expect(screen.getByTestId("admin-login-mfa")).toHaveTextContent("Lost the app? A recovery code works once. Start over");
});

test("the code page reads the challenge once and takes it out of its history entry", () => {
  renderVerify();
  expect(mockNavigate).toHaveBeenCalledWith(ADMIN_LOGIN_VERIFY, { replace: true, state: null });
  expect(destinations()).toEqual([]);
});

test.each([
  ["no router state (typed URL, bookmark, new tab)", null],
  ["an empty challenge", { challenge: "", redirect: "/admin/portal/support" }],
  ["only a redirect", { redirect: "/admin/portal/support" }],
])("a visit to the code page with %s goes to the sign-in page in its place", (_name, state) => {
  renderVerify(state);
  expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/login", { replace: true });
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
});

test.each([
  ["https://evil.example/x"],
  ["/admin/portal/login/verify"],
  [undefined],
])("a redirect of %p in router state is checked again and lands on the dashboard", async (redirect) => {
  mockVerifyMfa.mockImplementation(async () => { auth.user = PLATFORM; return PLATFORM; });
  renderVerify({ challenge: "chal-1", redirect });
  enterCode("123456");
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(ADMIN_HOME, { replace: true }));
  expect(mockNavigate).not.toHaveBeenCalledWith(expect.stringContaining("evil"), expect.anything());
});

test("the admin surface never offers to remember the device", () => {
  renderVerify();
  expect(screen.queryByTestId("admin-login-mfa-remember")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("a wrong code shows the message and stays on the code page", async () => {
  mockVerifyMfa.mockRejectedValue(httpError(401, "That code did not match"));
  renderVerify();
  enterCode("000000");
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent("That code did not match");
  expect(screen.getByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(destinations()).toEqual([]);
});

test.each([
  [401, "Sign in again"],
  [423, "Too many codes tried. Sign in again."],
])("a %s %s response goes back to the sign-in page with the message and the redirect", async (status, detail) => {
  mockVerifyMfa.mockRejectedValue(httpError(status, detail));
  renderVerify();
  enterCode("111111");
  await waitFor(() => expect(destinations()).toEqual([[SIGN_IN_WITH_REDIRECT, { replace: true, state: { notice: detail } }]]));
});

test("an ended challenge with the dashboard as target goes back to the plain sign-in page", async () => {
  mockVerifyMfa.mockRejectedValue(httpError(401, "Sign in again"));
  renderVerify({ challenge: "chal-1", redirect: ADMIN_HOME });
  enterCode("111111");
  await waitFor(() => expect(destinations()).toEqual([["/admin/portal/login", { replace: true, state: { notice: "Sign in again" } }]]));
});

test("start over abandons the challenge and goes back to the sign-in page with the redirect", () => {
  renderVerify();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));
  expect(destinations()).toEqual([[SIGN_IN_WITH_REDIRECT, { replace: true, state: null }]]);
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
  const d = deferred();
  mockVerifyMfa.mockReturnValue(d.promise);
  renderVerify();
  enterCode("123456");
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
  expect(destinations()).toEqual([]);
  d.resolve(PLATFORM);
});

test("a delayed success after the pending period still lands on the safe redirect", async () => {
  const d = await reachPendingVerification();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));   // ignored while pending
  expect(screen.getByTestId("admin-login-mfa")).toBeInTheDocument();
  auth.user = PLATFORM;
  d.resolve(PLATFORM);
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/support", { replace: true }));
  expect(destinations()).toEqual([["/admin/portal/support", { replace: true }]]);
});

test("a retryable failure re-enables the controls and Start over then works", async () => {
  const d = await reachPendingVerification();
  d.reject(httpError(401, "That code did not match"));
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent("That code did not match");
  expect(screen.getByTestId("admin-login-mfa-back")).not.toBeDisabled();
  expect(screen.getByTestId("admin-login-submit")).not.toBeDisabled();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));
  expect(destinations()).toEqual([[SIGN_IN_WITH_REDIRECT, { replace: true, state: null }]]);
});

test("Start over is enabled before any verification is sent", () => {
  renderVerify();
  expect(screen.getByTestId("admin-login-mfa-back")).not.toBeDisabled();
});

// ---------------------------------------------------------------------------
// History: the code page takes the sign-in page's entry
// ---------------------------------------------------------------------------

function HistoryProof() {
  const l = useLocation(), navigate = useNavigate();
  return <>
    <output data-testid="location">{l.pathname}{l.search}{l.hash}</output>
    <button onClick={() => navigate(-1)}>Back proof</button>
    <button onClick={() => navigate(1)}>Forward proof</button>
  </>;
}
// The real router follows every navigation, from the page before sign-in through sign-in and the code page.
function renderHistory() {
  mockFollowNavigation = true;
  return render(<MemoryRouter initialEntries={["/before", SIGN_IN_WITH_REDIRECT]} initialIndex={1}>
    <HistoryProof />
    <Routes>
      <Route path={ADMIN_LOGIN} element={<AdminLogin />} />
      <Route path={ADMIN_LOGIN_VERIFY} element={<AdminLoginVerify />} />
      <Route path="*" element={<div data-testid="elsewhere">Elsewhere</div>} />
    </Routes>
  </MemoryRouter>);
}
const where = () => screen.getByTestId("location").textContent;
async function toCodePageWithHistory() {
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: "chal-1" });
  renderHistory();
  fillCredentials();
  expect(await screen.findByTestId("admin-login-mfa")).toBeInTheDocument();
  expect(where()).toBe(ADMIN_LOGIN_VERIFY);
}

test("Back after a code sign-in reaches the page before sign-in, never the sign-in page, the code page or a replay", async () => {
  mockVerifyMfa.mockImplementation(async () => { auth.user = PLATFORM; return PLATFORM; });
  await toCodePageWithHistory();
  enterCode("123456");
  await waitFor(() => expect(where()).toBe("/admin/portal/support"));
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
  expect(screen.queryByTestId("admin-login-form")).toBeNull();
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  expect(mockVerifyMfa).toHaveBeenCalledTimes(1);
});

test("Back from the code page leaves sign-in, and Forward finds no challenge to reuse", async () => {
  await toCodePageWithHistory();
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  // Forward returns to the entry the code page emptied: the sign-in page takes its place, not the code page.
  fireEvent.click(screen.getByText("Forward proof"));
  await waitFor(() => expect(where()).toBe(ADMIN_LOGIN));
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-login-mfa")).toBeNull();
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

test("Start over leaves one sign-in entry: Back from the sign-in page reaches the page before it", async () => {
  await toCodePageWithHistory();
  fireEvent.click(screen.getByTestId("admin-login-mfa-back"));
  await waitFor(() => expect(where()).toBe(SIGN_IN_WITH_REDIRECT));
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
});

// ---------------------------------------------------------------------------
// Access restriction preserved
// ---------------------------------------------------------------------------

test("a customer account that completes the challenge is shown forbidden, not the portal", async () => {
  mockVerifyMfa.mockImplementation(async () => { auth.user = CUSTOMER; return CUSTOMER; });
  renderVerify();
  enterCode("123456");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalled());
  expect(await screen.findByTestId("admin-forbidden")).toBeInTheDocument();
  expect(destinations()).toEqual([]);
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
  ["/admin/portal/login/verify", ADMIN_HOME],
  ["/admin/portal/login/verify/", ADMIN_HOME],
  ["/admin/portal/login/anything", ADMIN_HOME],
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
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith(ADMIN_LOGIN_VERIFY, {
    replace: true, state: { challenge: "chal-2", redirect: "/admin/portal/users" },
  }));
  // The code page, with what the sign-in page handed it.
  cleanup(); mockNavigate.mockClear();
  renderVerify({ challenge: "chal-2", redirect: "/admin/portal/users" });
  enterCode("222222");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("chal-2", "222222", false));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/admin/portal/users", { replace: true }));
  expect(order).toEqual(["logout", "login", "verify"]);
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
