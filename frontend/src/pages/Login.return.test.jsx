import React, { createContext, useState } from "react";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { BrowserRouter, MemoryRouter, Routes, Route, useLocation, useNavigate } from "react-router-dom";
jest.mock("../context/AuthContext", () => ({ useAuth: () => require("react").useContext(mockAuthContext) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../components/Logo", () => ({ Logo: () => <span>Logo</span> }));
import { useAuth } from "../context/AuthContext";
import Login from "./Login";
import LoginVerify from "./LoginVerify";
import LoginRedirect from "../components/LoginRedirect";
import { redirectToLoginAfterExpiry } from "../lib/loginReturn";

const mockAuthContext = createContext(null);
const completeOwner = { id: "owner", role: "horse_owner", role_intake_completed: true };
const exact = "/my-bills?invoice_id=exact&facility_id=barn-a#details";
let loginCalls, mfaCalls;
// verifyFailures: errors the code step answers with, one per attempt, before it succeeds.
function Provider({ children, nextUser = completeOwner, mfa = false, failure = false, initialUser = null, verifyFailures = [] }) {
  const [user, setUser] = useState(initialUser);
  const login = async (...args) => { loginCalls.push(args); if (failure) throw new Error("refused"); if (mfa) return { mfa_required: true, challenge: "challenge" }; setUser(nextUser); return nextUser; };
  const verifyMfa = async (...args) => { mfaCalls.push(args); if (verifyFailures.length) throw verifyFailures.shift(); setUser(nextUser); return nextUser; };
  return <mockAuthContext.Provider value={{ user, login, verifyMfa }}>{children}</mockAuthContext.Provider>;
}
function Proof() { const l = useLocation(), navigate = useNavigate(); return <><output data-testid="location">{l.pathname}{l.search}{l.hash}</output><button onClick={() => navigate(-1)}>Back proof</button></>; }
function ProtectedProof() { return useAuth().user ? <div data-testid="invoice-page">Invoice</div> : <LoginRedirect />; }
function renderFlow(options = {}, entry = exact, previousEntries = ["/before"]) {
  return render(<MemoryRouter initialEntries={[...previousEntries, entry]} initialIndex={previousEntries.length}><Provider {...options}><Proof /><Routes>
    <Route path="/login" element={<Login />} /><Route path="/login/verify" element={<LoginVerify />} />
    <Route path="/my-bills" element={<ProtectedProof />} />
    <Route path="*" element={<div>Landing</div>} /></Routes></Provider></MemoryRouter>);
}
async function enterCode() {
  fireEvent.change(await screen.findByTestId("login-mfa-code"), { target: { value: "123456" } });
  await act(async () => { fireEvent.click(screen.getByTestId("login-submit")); });
}
async function submitLogin() {
  fireEvent.change(await screen.findByTestId("login-email"), { target: { value: "owner@example.com" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "test-only" } });
  await act(async () => { fireEvent.click(screen.getByTestId("login-submit")); });
}
beforeEach(() => { loginCalls = []; mfaCalls = []; });

test("guard -> actual login form -> exact invoice preserves query/hash and Back", async () => {
  renderFlow(); await submitLogin(); await screen.findByTestId("invoice-page");
  expect(screen.getByTestId("location")).toHaveTextContent(exact);
  expect(loginCalls).toHaveLength(1);
  await act(async () => { fireEvent.click(screen.getByText("Back proof")); });
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/before"));
});

test("MFA keeps the target but does not reach it before actual second-factor success", async () => {
  renderFlow({ mfa: true }); await submitLogin(); await screen.findByTestId("login-mfa");
  // The code page's address carries neither the target nor the challenge.
  expect(screen.getByTestId("location").textContent).toBe("/login/verify");
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
  await enterCode(); await screen.findByTestId("invoice-page");
  expect(screen.getByTestId("location")).toHaveTextContent(exact); expect(mfaCalls).toHaveLength(1);
  // The code page took the sign-in entry and the finished sign-in took the code page's: Back reaches the page
  // before sign-in, never the sign-in page, the code page or a replay of the invoice.
  await act(async () => { fireEvent.click(screen.getByText("Back proof")); });
  await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/before"));
  expect(screen.queryByTestId("login-email")).not.toBeInTheDocument();
  expect(screen.queryByTestId("login-mfa")).not.toBeInTheDocument();
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
  expect(mfaCalls).toHaveLength(1);
});

test("an expired code step goes back to sign-in with the message and keeps the invoice target", async () => {
  const expired = Object.assign(new Error("401"), { response: { status: 401, data: { detail: "Sign in again" } } });
  renderFlow({ mfa: true, verifyFailures: [expired] }); await submitLogin(); await enterCode();
  await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/login"));
  expect(screen.getByTestId("login-error")).toHaveTextContent("Sign in again");
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
  await submitLogin(); await enterCode(); await screen.findByTestId("invoice-page");
  expect(screen.getByTestId("location")).toHaveTextContent(exact);
  expect(loginCalls).toHaveLength(2); expect(mfaCalls).toHaveLength(2);
  await act(async () => { fireEvent.click(screen.getByText("Back proof")); });
  await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/before"));
});

test.each(["//outside.example/x", "/login/verify", "/admin/portal/users"])("a forged %s target through the code page still lands on the role's own page", async returnTo => {
  renderFlow({ mfa: true }, { pathname: "/login", state: { returnTo } }); await submitLogin(); await enterCode();
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/owner"));
  expect(mfaCalls).toHaveLength(1);
});

test("Start Over on the code page keeps the invoice target for the next sign-in", async () => {
  renderFlow({ mfa: true }); await submitLogin(); await screen.findByTestId("login-mfa");
  await act(async () => { fireEvent.click(screen.getByTestId("login-mfa-back")); });
  await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/login"));
  expect(mfaCalls).toHaveLength(0);
  await submitLogin(); await enterCode(); await screen.findByTestId("invoice-page");
  expect(screen.getByTestId("location")).toHaveTextContent(exact);
  await act(async () => { fireEvent.click(screen.getByText("Back proof")); });
  await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/before"));
});

test("failed authentication retains sign-in and exposes no invoice", async () => {
  renderFlow({ failure: true }); await submitLogin(); await screen.findByTestId("login-error");
  expect(screen.getByTestId("location")).toHaveTextContent("/login"); expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
});

test("guardian intake takes precedence over a valid invoice return target", async () => {
  renderFlow({ nextUser: { id: "parent", role: "parent", role_intake_completed: false } }); await submitLogin();
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/role-intake/guardian"));
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
});

test.each(["//outside.example/x", "/login?next=/my-bills", "/%256cogin", "/admin/portal/users"])("forged router state %s cannot redirect externally, loop or enter admin", async returnTo => {
  renderFlow({}, { pathname: "/login", state: { returnTo } }); await submitLogin();
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/owner"));
});


test("expiry history state survives router remount, returns after sign-in and is consumed once", async () => {
  window.history.replaceState({ idx: 2, key: "expired-page" }, "", exact);
  const reload = jest.fn();
  redirectToLoginAfterExpiry({
    history: window.history,
    location: { pathname: window.location.pathname, search: window.location.search, hash: window.location.hash, reload, assign: jest.fn() },
  });
  expect(window.location.pathname).toBe("/login");
  expect(window.location.search).toBe(""); expect(window.location.hash).toBe("");
  expect(reload).toHaveBeenCalledTimes(1);
  const view = render(<BrowserRouter><Provider><Proof /><Routes>
    <Route path="/login" element={<Login />} /><Route path="/my-bills" element={<ProtectedProof />} />
    <Route path="*" element={<div>Landing</div>} /></Routes></Provider></BrowserRouter>);
  try {
    await submitLogin(); await screen.findByTestId("invoice-page");
    expect(screen.getByTestId("location")).toHaveTextContent(exact);
    expect(window.history.state.usr).toBeNull();
    expect(loginCalls).toHaveLength(1);
  } finally { view.unmount(); window.history.replaceState(null, "", "/"); }
});


test("Back to an older login entry cannot replay its stale invoice return target", async () => {
  renderFlow({}, exact, ["/before", { pathname: "/login", state: { returnTo: exact } }]);
  await submitLogin(); await screen.findByTestId("invoice-page");
  expect(screen.getByTestId("location")).toHaveTextContent(exact);
  await act(async () => { fireEvent.click(screen.getByText("Back proof")); });
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/owner"));
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
  expect(loginCalls).toHaveLength(1);
});

test("browser history Back after invoice sign-in consumes an older login target without returning to the invoice", async () => {
  window.history.replaceState({ idx: 0, key: "safe-parent", usr: null }, "", "/before");
  window.history.pushState({ idx: 1, key: "older-login", usr: { returnTo: exact } }, "", "/login");
  window.history.pushState({ idx: 2, key: "new-invoice", usr: null }, "", exact);
  const view = render(<BrowserRouter><Provider><Proof /><Routes>
    <Route path="/login" element={<Login />} /><Route path="/my-bills" element={<ProtectedProof />} />
    <Route path="*" element={<div>Landing</div>} /></Routes></Provider></BrowserRouter>);
  try {
    await submitLogin(); await screen.findByTestId("invoice-page");
    expect(screen.getByTestId("location")).toHaveTextContent(exact);
    await act(async () => { window.history.back(); });
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/owner"));
    expect(window.history.state.usr).toBeNull();
    expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
    expect(loginCalls).toHaveLength(1);
  } finally { view.unmount(); window.history.replaceState(null, "", "/"); }
});


test.each([
  [completeOwner, "/dashboard/owner"],
  [{ id: "guardian", role: "parent", role_intake_completed: false }, "/role-intake/guardian"],
  [{ id: "facility", role: "barn_owner", facility_setup_complete: false }, "/setup/facility"],
  [{ id: "subscriber", role: "horse_owner", role_intake_completed: true, subscription_plan_code: "individual_owner", subscription_status: "past_due" }, "/billing/subscription"],
])("existing session uses its current role/setup landing instead of an old login target: %s", async (initialUser, expected) => {
  renderFlow({ initialUser }, { pathname: "/login", state: { returnTo: exact } });
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(expected));
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
  expect(loginCalls).toHaveLength(0); expect(mfaCalls).toHaveLength(0);
});

test.each(["/billing", "/dashboard/facility"])("fresh owner sign-in does not reuse a former facility account's %s return", async returnTo => {
  renderFlow({}, { pathname: "/login", state: { returnTo } });
  await submitLogin();
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/owner"));
  expect(loginCalls).toHaveLength(1);
});

test.each([
  [{ id: "manager", role: "barn_manager", facility_setup_complete: true }, "/my-horses/care?horse=opaque%2Fhorse#notes", "/dashboard/manager"],
  [completeOwner, "/feed?view=today#instructions", "/dashboard/owner"],
])("actual sign-in uses the new role's landing when the old care destination is forbidden", async (nextUser, returnTo, expected) => {
  renderFlow({ nextUser }, { pathname: "/login", state: { returnTo } });
  await submitLogin();
  await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(expected));
  expect(loginCalls).toHaveLength(1);
});


test("a session a guardian now manages arrives with that reason shown (founder answer 13)", async () => {
  const { GUARDIAN_MANAGED_MESSAGE } = require("../lib/guardianManaged");
  renderFlow({}, { pathname: "/login", state: { notice: GUARDIAN_MANAGED_MESSAGE } });
  expect(await screen.findByTestId("login-error")).toHaveTextContent(GUARDIAN_MANAGED_MESSAGE);
});

test("a device cleared because it was reported lost arrives with that reason shown", async () => {
  const { LOST_DEVICE_NOTICE } = require("../lib/deviceClear");
  renderFlow({}, { pathname: "/login", state: { notice: LOST_DEVICE_NOTICE } });
  expect(await screen.findByTestId("login-error")).toHaveTextContent(LOST_DEVICE_NOTICE);
});

test("any other text in router state is never shown as a reason", async () => {
  renderFlow({}, { pathname: "/login", state: { notice: "Enter your card number to continue" } });
  await screen.findByTestId("login-email");
  expect(screen.queryByTestId("login-error")).not.toBeInTheDocument();
});
