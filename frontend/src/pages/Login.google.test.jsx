import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api, tokens } from "../lib/api";
import Login from "./Login";
import LoginVerify from "./LoginVerify";
import { signInWithGoogleOnIOS } from "../native/googleAccountSignIn";

const mockNavigate = jest.fn();
const mockGoogleLogin = jest.fn();
const mockLogin = jest.fn();
const mockVerifyMfa = jest.fn();
// Navigation is recorded; a test that sets mockFollowNavigation also follows it, so the next page renders.
let mockFollowNavigation = false;
jest.mock("react-router-dom", () => {
  const actual = jest.requireActual("react-router-dom");
  return { ...actual, useNavigate: () => {
    const navigate = actual.useNavigate();
    return mockFollowNavigation ? (...args) => { mockNavigate(...args); return navigate(...args); } : mockNavigate;
  } };
});
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, sessionIdentity: { version: () => 1, get: () => null }, tokens: { getAccess: jest.fn(() => null) } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({
  login: mockLogin, loginWithGoogle: mockGoogleLogin, verifyMfa: mockVerifyMfa, user: null,
}) }));
jest.mock("../native/googleAccountSignIn", () => ({ signInWithGoogleOnIOS: jest.fn() }));

let credentialCallback;
const renderLogin = () => render(<MemoryRouter><Login /></MemoryRouter>);
const chooseGoogle = async () => fireEvent.click(await screen.findByRole("button", { name: "Sign in with Google" }));
beforeEach(() => {
  jest.clearAllMocks();
  mockFollowNavigation = false;
  tokens.getAccess.mockReturnValue(null);
  api.get.mockResolvedValue({ data: { client_id: "web-id" } });
  api.post.mockResolvedValue({ data: { client_id: "web-id", nonce: "server-nonce" } });
  window.google = { accounts: { id: {
    initialize: jest.fn(options => { credentialCallback = options.callback; }),
    renderButton: jest.fn(node => { node.textContent = "Mock Google account chooser"; }),
    prompt: jest.fn(),
  } } };
});
afterEach(() => { delete window.google; delete window.Capacitor; });

test("web submits an explicit Google credential and nonce, then lands on the code page for the ordinary MFA step", async () => {
  mockFollowNavigation = true;
  mockGoogleLogin.mockResolvedValue({ mfa_required: true, challenge: "mfa-challenge" });
  mockVerifyMfa.mockResolvedValue({ id: "one", role: "barn_manager" });
  render(<MemoryRouter initialEntries={["/login"]}><Routes>
    <Route path="/login" element={<Login />} />
    <Route path="/login/verify" element={<LoginVerify />} />
    <Route path="*" element={<div data-testid="landing">Landing</div>} />
  </Routes></MemoryRouter>);
  await chooseGoogle();
  await screen.findByText("Mock Google account chooser");
  expect(window.google.accounts.id.initialize).toHaveBeenCalledWith(expect.objectContaining({
    client_id: "web-id", nonce: "server-nonce", auto_select: false,
  }));
  expect(window.google.accounts.id.prompt).not.toHaveBeenCalled();
  await act(async () => credentialCallback({ credential: "synthetic-token" }));
  expect(mockGoogleLogin).toHaveBeenCalledWith("synthetic-token", "server-nonce", expect.any(AbortSignal));
  // What the code page needs goes in router state only, never the URL.
  expect(mockNavigate).toHaveBeenCalledWith("/login/verify", { state: { challenge: "mfa-challenge", fromGoogle: true, canRemember: true } });
  expect(await screen.findByTestId("login-mfa")).toBeVisible();
  expect(screen.queryByTestId("login-email")).toBeNull();
  expect(screen.queryByRole("button", { name: "Sign in with Google" })).toBeNull();
  expect(screen.getByTestId("login-verify-form").checkValidity()).toBe(true);
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("login-submit"));
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith("mfa-challenge", "123456", true));
  expect(await screen.findByTestId("landing")).toBeInTheDocument();
  expect(mockNavigate).toHaveBeenLastCalledWith(expect.not.stringContaining("/login"), { replace: true });
});

test("password sign-in retires an open Google chooser even when the password attempt fails", async () => {
  mockLogin.mockRejectedValue(new Error("denied"));
  renderLogin();
  await chooseGoogle();
  await screen.findByText("Mock Google account chooser");
  const stale = credentialCallback;
  fireEvent.click(screen.getByTestId("login-submit"));
  await screen.findByTestId("login-error");
  await act(async () => stale({ credential: "stale-token" }));
  expect(mockGoogleLogin).not.toHaveBeenCalled();
});

test("native cancellation permits another iOS attempt without web GIS", async () => {
  window.Capacitor = { isNativePlatform: () => true, getPlatform: () => "ios" };
  signInWithGoogleOnIOS.mockRejectedValueOnce(Object.assign(new Error(), { code: "canceled" }))
    .mockResolvedValueOnce("native-token");
  mockGoogleLogin.mockResolvedValue({ id: "one", role: "barn_manager" });
  renderLogin();
  await chooseGoogle();
  await waitFor(() => expect(signInWithGoogleOnIOS).toHaveBeenCalledWith({ clientId: "web-id", nonce: "server-nonce" }));
  await chooseGoogle();
  await waitFor(() => expect(mockGoogleLogin).toHaveBeenCalledWith("native-token", "server-nonce", expect.any(AbortSignal)));
  expect(window.google.accounts.id.initialize).not.toHaveBeenCalled();
});

test.each(["android", "unconfigured"])("%s leaves password login available", async mode => {
  if (mode === "android") window.Capacitor = { isNativePlatform: () => true, getPlatform: () => mode };
  else api.get.mockResolvedValue({ data: { client_id: null } });
  await act(async () => renderLogin());
  expect(screen.queryByRole("button", { name: "Sign in with Google" })).toBeNull();
  expect(screen.getByTestId("login-submit")).toBeEnabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a failed challenge leaves the local sign-in and fresh Google retry available", async () => {
  api.post.mockRejectedValueOnce(new Error("offline"));
  renderLogin();
  const start = await screen.findByRole("button", { name: "Sign in with Google" });
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(start);
  expect(await screen.findByRole("alert")).toHaveTextContent(/Google/);
  expect(screen.getByTestId("login-submit")).toBeEnabled();
  await chooseGoogle();
  await screen.findByText("Mock Google account chooser");
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("the web SDK loads from Google only on request and a blocked load can be retried", async () => {
  const gis = window.google;
  delete window.google;
  renderLogin();
  const src = 'script[src="https://accounts.google.com/gsi/client"]';
  expect(document.querySelector(src)).toBeNull();
  await chooseGoogle();
  await waitFor(() => expect(document.querySelector(src)).not.toBeNull());
  fireEvent.error(document.querySelector(src));
  await screen.findByRole("alert");
  expect(document.querySelector(src)).toBeNull();
  await chooseGoogle();
  await waitFor(() => expect(document.querySelector(src)).not.toBeNull());
  window.google = gis;
  fireEvent.load(document.querySelector(src));
  await screen.findByText("Mock Google account chooser");
  document.querySelector(src).remove();
});

test("credentials changed by another tab retire an outstanding chooser before its callback", async () => {
  renderLogin();
  await chooseGoogle();
  await screen.findByText("Mock Google account chooser");
  tokens.getAccess.mockReturnValue("different-equinesync-session");
  await act(async () => credentialCallback({ credential: "stale-token" }));
  expect(mockGoogleLogin).not.toHaveBeenCalled();
});

test("leaving the login page cancels an in-flight Google exchange", async () => {
  let finish;
  mockGoogleLogin.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = renderLogin();
  await chooseGoogle();
  await screen.findByText("Mock Google account chooser");
  act(() => { credentialCallback({ credential: "test-token" }); });
  await waitFor(() => expect(finish).toBeDefined());
  const signal = mockGoogleLogin.mock.calls[0][2];
  view.unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () => finish({ id: "late-user", role: "barn_manager" }));
  expect(mockNavigate).not.toHaveBeenCalled();
});
