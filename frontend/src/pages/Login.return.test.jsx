import React, { createContext, useState } from "react";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { BrowserRouter, MemoryRouter, Routes, Route, useLocation, useNavigate } from "react-router-dom";
jest.mock("../context/AuthContext", () => ({ useAuth: () => require("react").useContext(mockAuthContext) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../components/Logo", () => ({ Logo: () => <span>Logo</span> }));
import { useAuth } from "../context/AuthContext";
import Login from "./Login";
import LoginRedirect from "../components/LoginRedirect";
import { redirectToLoginAfterExpiry } from "../lib/loginReturn";

const mockAuthContext = createContext(null);
const completeOwner = { id: "owner", role: "horse_owner", role_intake_completed: true };
const exact = "/my-bills?invoice_id=exact&facility_id=barn-a#details";
let loginCalls, mfaCalls;
function Provider({ children, nextUser = completeOwner, mfa = false, failure = false }) {
  const [user, setUser] = useState(null);
  const login = async (...args) => { loginCalls.push(args); if (failure) throw new Error("refused"); if (mfa) return { mfa_required: true, challenge: "challenge" }; setUser(nextUser); return nextUser; };
  const verifyMfa = async (...args) => { mfaCalls.push(args); setUser(nextUser); return nextUser; };
  return <mockAuthContext.Provider value={{ user, login, verifyMfa }}>{children}</mockAuthContext.Provider>;
}
function Proof() { const l = useLocation(), navigate = useNavigate(); return <><output data-testid="location">{l.pathname}{l.search}{l.hash}</output><button onClick={() => navigate(-1)}>Back proof</button></>; }
function ProtectedProof() { return useAuth().user ? <div data-testid="invoice-page">Invoice</div> : <LoginRedirect />; }
function renderFlow(options = {}, entry = exact) {
  return render(<MemoryRouter initialEntries={["/before", entry]} initialIndex={1}><Provider {...options}><Proof /><Routes>
    <Route path="/login" element={<Login />} /><Route path="/my-bills" element={<ProtectedProof />} />
    <Route path="*" element={<div>Landing</div>} /></Routes></Provider></MemoryRouter>);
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
  expect(screen.getByTestId("location")).toHaveTextContent("/login");
  expect(screen.queryByTestId("invoice-page")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "123456" } });
  await act(async () => { fireEvent.click(screen.getByTestId("login-submit")); }); await screen.findByTestId("invoice-page");
  expect(screen.getByTestId("location")).toHaveTextContent(exact); expect(mfaCalls).toHaveLength(1);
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
