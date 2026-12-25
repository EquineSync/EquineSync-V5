// P01-D (Codex R-465-05): "Sign in again" really re-authenticates. Real
// AuthProvider + AdminLayout + AdminLogin under a real router; only the HTTP
// layer, storage, analytics and native bridges are mocked, with the documented
// response shapes. The old behaviour (a full-page link that restored the same
// refused session and bounced back) is what these cases rule out.
import React from "react";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { MemoryRouter, Routes, Route, useLocation } from "react-router-dom";

jest.mock("../../lib/api", () => {
  let access = "existing-access";
  let refresh = "existing-refresh";
  let identity = null;
  return {
    api: { get: jest.fn(), post: jest.fn(), interceptors: { response: { use: jest.fn(() => 1), eject: jest.fn() } } },
    tokens: {
      getAccess: () => access,
      getRefresh: () => refresh,
      set: ({ token, refresh_token }) => { if (token) access = token; if (refresh_token) refresh = refresh_token; },
      clear: () => { access = null; refresh = null; },
      _reset: () => { access = "existing-access"; refresh = "existing-refresh"; },
    },
    activeBarn: { get: () => null, set: jest.fn(), clear: jest.fn() },
    sessionIdentity: {
      set: (u) => { identity = u; }, get: () => identity, version: () => 1,
      beginValidation: () => ({}), validationCurrent: () => true, credentialsCurrent: () => true, invalidate: jest.fn(),
    },
    SESSION_INVALIDATED_EVENT: "equine:session-invalidated",
    parseDate: (s) => new Date(s),
  };
});
jest.mock("../../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../../lib/recoveryLifecycle", () => ({ requestRecoveryLeave: (fn) => fn(), sealRecovery: () => Promise.resolve(true) }));
jest.mock("../../native/pushRegistration", () => ({ disableNativePush: jest.fn(), registerNativePush: jest.fn() }));
jest.mock("../../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn() }));
jest.mock("../../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));
jest.mock("./AdminSidebar", () => () => <nav data-testid="sidebar" />);
jest.mock("./AdminTopbar", () => () => <header data-testid="topbar" />);
jest.mock("../../components/MfaCard", () => () => <div data-testid="mfa-card">enrol here</div>);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import { api, tokens } from "../../lib/api";
import { AuthProvider } from "../../context/AuthContext";
import AdminLayout from "./AdminLayout";
import AdminLogin from "./AdminLogin";
import AdminLoginVerify from "./AdminLoginVerify";

const PLATFORM = { id: "u-founder", role: "horse_owner", platform_role: "super_admin", email: "founder@equinesync.test" };

function Where() {
  const l = useLocation();
  return <output data-testid="location">{l.pathname}{l.search}{l.hash}</output>;
}

function mount(entry) {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={[entry]}>
        <Where />
        <Routes>
          <Route path="/admin/portal/login" element={<AdminLogin />} />
          <Route path="/admin/portal/login/verify" element={<AdminLoginVerify />} />
          <Route path="/admin/portal" element={<AdminLayout />}>
            <Route path="dashboard" element={<p data-testid="dashboard-content">dashboard</p>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
}

// The server, as the documented shapes describe it: /auth/me answers with the
// current user and verdict; logout, login and verify answer as routes/auth.py does.
function server(initialCode) {
  const state = { me: { ...PLATFORM, privileged_session: { ok: false, code: initialCode } }, calls: [] };
  api.get.mockImplementation((url) => {
    state.calls.push(`GET ${url}`);
    if (url === "/auth/me") return Promise.resolve({ data: state.me });
    if (url === "/admin/portal/health") return Promise.resolve({ data: { status: "ok", audit: { degraded: false } } });
    return Promise.resolve({ data: {} });
  });
  api.post.mockImplementation((url, body) => {
    state.calls.push(`POST ${url}`);
    if (url === "/auth/logout") { state.loggedOut = body; return Promise.resolve({ data: { ok: true } }); }
    if (url === "/auth/login") return Promise.resolve({ data: { mfa_required: true, challenge: "chal-int" } });
    if (url === "/auth/mfa/verify") {
      if (state.verifyRefusal) {
        const refusal = state.verifyRefusal; state.verifyRefusal = null;
        return Promise.reject(Object.assign(new Error(String(refusal.status)), { response: { status: refusal.status, data: { detail: refusal.detail } } }));
      }
      state.me = { ...PLATFORM, privileged_session: { ok: true, code: null, step_up_at: "2026-10-19T16:00:00+00:00" } };
      return Promise.resolve({ data: { token: "new-access", refresh_token: "new-refresh", user: state.me } });
    }
    return Promise.resolve({ data: {} });
  });
  return state;
}

function signIn() {
  fireEvent.change(screen.getByTestId("admin-login-email"), { target: { value: PLATFORM.email } });
  fireEvent.change(screen.getByTestId("admin-login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
}

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); tokens._reset(); });
afterEach(cleanup);

test.each(["expired_idle", "expired_absolute", "revoked", "mfa_not_proven", "no_session", "no_verdict"])(
  "%s: Sign in again ends the refused session, shows the credential form, and a password + code sign-in reaches the portal", async (code) => {
  const state = server(code);
  mount("/admin/portal/dashboard");
  const notice = await screen.findByTestId("admin-session-ended");
  expect(notice).toHaveAttribute("data-code", code);
  fireEvent.click(screen.getByTestId("admin-session-ended-signin"));
  // The refused sign-in is ended server-side (refresh token and privileged session revoked) ...
  await waitFor(() => expect(state.loggedOut).toEqual({ refresh_token: "existing-refresh" }));
  // ... and the login page shows its form, not the same refused session again.
  expect(await screen.findByTestId("admin-login-form")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-session-ended")).toBeNull();
  expect(tokens.getAccess()).toBeNull();
  signIn();
  expect(await screen.findByTestId("admin-login-mfa")).toBeInTheDocument();
  // The code step is its own page; its address carries no challenge.
  expect(screen.getByTestId("location").textContent).toBe("/admin/portal/login/verify");
  expect(screen.queryByTestId("admin-login-email")).toBeNull();
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  // The new session (ok verdict from the sign-in response) lands on the page the visit was headed to.
  expect(await screen.findByTestId("dashboard-content")).toBeInTheDocument();
  expect(screen.getByTestId("admin-layout-shell")).toBeInTheDocument();
  expect(tokens.getAccess()).toBe("new-access");
  const posts = state.calls.filter((c) => c.startsWith("POST"));
  expect(posts).toEqual(["POST /auth/logout", "POST /auth/login", "POST /auth/mfa/verify"]);
});

test("first enrolment: Sign in again with a code ends the password-only session and the code sign-in holds the proof", async () => {
  const state = server("enrolment_required");
  mount("/admin/portal/dashboard");
  expect(await screen.findByTestId("admin-enrolment-required")).toBeInTheDocument();
  // The factor is confirmed meanwhile (the server now reports mfa_not_proven for this password session).
  state.me = { ...PLATFORM, privileged_session: { ok: false, code: "mfa_not_proven" } };
  fireEvent.click(screen.getByTestId("admin-enrolment-signin"));
  await waitFor(() => expect(state.loggedOut).toEqual({ refresh_token: "existing-refresh" }));
  expect(await screen.findByTestId("admin-login-form")).toBeInTheDocument();
  signIn();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "654321" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  expect(await screen.findByTestId("dashboard-content")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-enrolment-required")).toBeNull();
});

test("opening the login page directly with a refused session shows the form (no bounce) and submitting ends that session first", async () => {
  const state = server("expired_absolute");
  mount("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fdashboard");
  expect(await screen.findByTestId("admin-login-reauth")).toHaveAttribute("data-code", "expired_absolute");
  expect(screen.queryByTestId("admin-session-ended")).toBeNull();
  signIn();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "111111" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  expect(await screen.findByTestId("dashboard-content")).toBeInTheDocument();
  expect(state.calls.filter((c) => c.startsWith("POST"))).toEqual(["POST /auth/logout", "POST /auth/login", "POST /auth/mfa/verify"]);
});

test.each([
  [401, "Sign in again"],
  [423, "Too many codes tried. Sign in again."],
])("a %s %s on the code page goes back to the sign-in form with the message, and a fresh sign-in reaches the portal", async (status, detail) => {
  const state = server("expired_absolute");
  state.verifyRefusal = { status, detail };
  mount("/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fdashboard");
  await screen.findByTestId("admin-login-reauth");
  signIn();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "111111" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  expect(await screen.findByTestId("admin-login-error")).toHaveTextContent(detail);
  expect(screen.getByTestId("admin-login-email")).toBeInTheDocument();
  // The dashboard is where a sign-in lands by default, so the sign-in page needs no redirect for it.
  expect(screen.getByTestId("location").textContent).toBe("/admin/portal/login");
  signIn();
  await screen.findByTestId("admin-login-mfa");
  fireEvent.change(screen.getByTestId("admin-login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("admin-login-submit"));
  expect(await screen.findByTestId("dashboard-content")).toBeInTheDocument();
  expect(state.calls.filter((c) => c.startsWith("POST"))).toEqual(
    ["POST /auth/logout", "POST /auth/login", "POST /auth/mfa/verify", "POST /auth/login", "POST /auth/mfa/verify"]);
});

test("an ok session is untouched: the portal renders and nothing is signed out", async () => {
  const state = server(null);
  state.me = { ...PLATFORM, privileged_session: { ok: true, code: null } };
  mount("/admin/portal/dashboard");
  expect(await screen.findByTestId("dashboard-content")).toBeInTheDocument();
  expect(state.calls.filter((c) => c.startsWith("POST"))).toEqual([]);
});
