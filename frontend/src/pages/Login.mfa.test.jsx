// G1 WS-E (ES-FEAT-IDENTITY-004): when the account has a second factor, the sign-in page sends the person to the code
// page (/login/verify), which asks only for the code. What the code page needs travels in router state only.
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { BrowserRouter, MemoryRouter, Routes, Route, useLocation, useNavigate } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, tokens: { get: jest.fn(), set: jest.fn() } }));
const mockLogin = jest.fn();
const mockVerifyMfa = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ login: mockLogin, verifyMfa: mockVerifyMfa, user: null }) }));
import Login from "./Login";
import LoginVerify from "./LoginVerify";
import { resolveLoginReturnPath } from "../lib/roleLanding";

const MANAGER = { id: "u1", role: "barn_manager" };
const CHALLENGE = "synthetic-challenge-7f3a";

function Proof() {
  const l = useLocation(), navigate = useNavigate();
  return <>
    <output data-testid="location">{l.pathname}{l.search}{l.hash}</output>
    <button onClick={() => navigate(-1)}>Back proof</button>
    <button onClick={() => navigate(1)}>Forward proof</button>
  </>;
}
const routes = <Routes>
  <Route path="/login" element={<Login />} />
  <Route path="/login/verify" element={<LoginVerify />} />
  <Route path="*" element={<div data-testid="landing">Landing</div>} />
</Routes>;
const renderAt = (entries = ["/before", "/login"]) =>
  render(<MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}><Proof />{routes}</MemoryRouter>);
const where = () => screen.getByTestId("location").textContent;

function submitPassword() {
  fireEvent.change(screen.getByTestId("login-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("login-password"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("login-submit"));
}
async function toCodePage(challenge = { mfa_required: true, challenge: CHALLENGE }) {
  mockLogin.mockResolvedValue(challenge);
  renderAt();
  submitPassword();
  expect(await screen.findByTestId("login-mfa")).toBeInTheDocument();
}
function enterCode(code) {
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: code } });
  fireEvent.click(screen.getByTestId("login-submit"));
}
const httpError = (status, detail) => Object.assign(new Error(String(status)), { response: { status, data: { detail } } });

beforeEach(() => { jest.clearAllMocks(); mockVerifyMfa.mockResolvedValue(MANAGER); });

test("a challenge sends the person to the code page, which asks only for the code, and the code signs in", async () => {
  await toCodePage();
  expect(where()).toBe("/login/verify");
  expect(screen.getByRole("heading", { name: "Enter Your Code" })).toBeInTheDocument();
  expect(screen.queryByTestId("login-email")).toBeNull();
  expect(screen.queryByTestId("login-password")).toBeNull();
  expect(screen.queryByTestId("forgot-password-link")).toBeNull();
  expect(screen.getByTestId("login-submit")).toBeDisabled();
  expect(screen.getByTestId("login-submit")).toHaveTextContent("Verify code");
  enterCode("123456");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith(CHALLENGE, "123456", true));
  await waitFor(() => expect(where()).toBe(resolveLoginReturnPath(MANAGER, null)));
  expect(screen.getByTestId("landing")).toBeInTheDocument();
});

test("the code page keeps today's code-step words", async () => {
  await toCodePage();
  expect(screen.getByLabelText("Code from your authenticator app")).toBe(screen.getByTestId("login-mfa-code"));
  expect(screen.getByText("6 digits, or a recovery code")).toBeInTheDocument();
  expect(screen.getByText("Remember this device for 30 days")).toBeInTheDocument();
  expect(screen.getByTestId("login-mfa")).toHaveTextContent("Lost the app? A recovery code works once. Start over");
});

test("unticking remember-this-device sends false", async () => {
  await toCodePage();
  expect(screen.getByTestId("login-mfa-remember")).toBeChecked();
  fireEvent.click(screen.getByTestId("login-mfa-remember"));
  enterCode("654321");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith(CHALLENGE, "654321", false));
});

// Sitting 15: a platform role is never remembered (P01-D), and the challenge now says so (can_remember_device).
// The box is hidden when it says no; it shows, ticked, when it says yes or when an older server sends nothing.
test("an account the server never remembers gets no remember-this-device box, and the code goes with false", async () => {
  await toCodePage({ mfa_required: true, challenge: CHALLENGE, can_remember_device: false });
  expect(screen.queryByTestId("login-mfa-remember")).toBeNull();
  expect(screen.queryByText("Remember this device for 30 days")).toBeNull();
  enterCode("111222");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith(CHALLENGE, "111222", false));
});

test.each([["says it can", { can_remember_device: true }], ["sends no field (an older server)", {}]])(
  "the remember-this-device box shows, ticked, when the server %s", async (_name, field) => {
    await toCodePage({ mfa_required: true, challenge: CHALLENGE, ...field });
    expect(screen.getByTestId("login-mfa-remember")).toBeChecked();
    expect(screen.getByText("Remember this device for 30 days")).toBeInTheDocument();
    enterCode("333444");
    await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith(CHALLENGE, "333444", true));
  });

test("the challenge is never in the URL, a query string or storage, and leaves history once the code page reads it", async () => {
  window.history.replaceState(null, "", "/login");
  mockLogin.mockResolvedValue({ mfa_required: true, challenge: CHALLENGE });
  const view = render(<BrowserRouter><Proof />{routes}</BrowserRouter>);
  try {
    submitPassword();
    await screen.findByTestId("login-mfa");
    expect(window.location.pathname).toBe("/login/verify");
    expect(window.location.search).toBe("");
    expect(window.location.hash).toBe("");
    expect(window.location.href).not.toContain(CHALLENGE);
    await waitFor(() => expect(window.history.state?.usr ?? null).toBeNull());
    expect(JSON.stringify(window.history.state)).not.toContain(CHALLENGE);
    for (const store of [window.localStorage, window.sessionStorage]) {
      for (let i = 0; i < store.length; i += 1) expect(store.getItem(store.key(i))).not.toContain(CHALLENGE);
    }
    // A reload of the code page finds no challenge, so it goes to the sign-in page.
    view.unmount();
    render(<BrowserRouter><Proof />{routes}</BrowserRouter>);
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
    expect(screen.getByTestId("login-email")).toBeInTheDocument();
  } finally { window.history.replaceState(null, "", "/"); }
});

test.each([
  ["no router state (typed URL, bookmark, new tab)", "/login/verify"],
  ["an empty challenge", { pathname: "/login/verify", state: { challenge: "" } }],
  ["a challenge that is not text", { pathname: "/login/verify", state: { challenge: 42 } }],
  ["only a return target", { pathname: "/login/verify", state: { returnTo: "/my-bills" } }],
])("a visit to the code page with %s goes to the sign-in page in its place", async (_name, entry) => {
  renderAt(["/before", entry]);
  await waitFor(() => expect(where()).toBe("/login"));
  expect(screen.getByTestId("login-email")).toBeInTheDocument();
  expect(screen.queryByTestId("login-mfa")).toBeNull();
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

// The code page takes the sign-in page's history entry, so the sign-in is one entry, as with the old inline code box.
test("Back after a code sign-in reaches the page before sign-in", async () => {
  await toCodePage();
  enterCode("123456");
  await waitFor(() => expect(screen.getByTestId("landing")).toBeInTheDocument());
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
  expect(mockVerifyMfa).toHaveBeenCalledTimes(1);
});

test("Back from the code page leaves sign-in and never reaches the code page again", async () => {
  await toCodePage();
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
  expect(screen.queryByTestId("login-mfa")).toBeNull();
  // Forward returns to the entry the code page emptied: the sign-in page takes its place, not the code page.
  fireEvent.click(screen.getByText("Forward proof"));
  await waitFor(() => expect(where()).toBe("/login"));
  expect(screen.getByTestId("login-email")).toBeInTheDocument();
  expect(screen.queryByTestId("login-mfa")).toBeNull();
  expect(mockVerifyMfa).not.toHaveBeenCalled();
});

test("Start over goes back to the sign-in page without sending the code, in a single sign-in entry", async () => {
  await toCodePage();
  fireEvent.change(screen.getByTestId("login-mfa-code"), { target: { value: "123" } });
  expect(screen.getByTestId("login-mfa-back")).toBeEnabled();
  fireEvent.click(screen.getByTestId("login-mfa-back"));
  await waitFor(() => expect(where()).toBe("/login"));
  expect(screen.getByTestId("login-email")).toBeInTheDocument();
  expect(screen.queryByTestId("login-error")).toBeNull();
  expect(mockVerifyMfa).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
});

test("while a code is being checked Start over is unavailable; the page stays put and the check finishes the sign-in", async () => {
  let finish;
  mockVerifyMfa.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  await toCodePage();
  enterCode("123456");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenCalledWith(CHALLENGE, "123456", true));
  expect(screen.getByTestId("login-submit")).toHaveTextContent("Signing in…");
  expect(screen.getByTestId("login-mfa-back")).toBeDisabled();
  fireEvent.click(screen.getByTestId("login-mfa-back"));
  expect(where()).toBe("/login/verify");
  expect(screen.getByTestId("login-mfa")).toBeInTheDocument();
  expect(screen.queryByTestId("login-email")).toBeNull();
  await act(async () => { finish(MANAGER); });
  await waitFor(() => expect(where()).toBe(resolveLoginReturnPath(MANAGER, null)));
  expect(screen.getByTestId("landing")).toBeInTheDocument();
  expect(mockVerifyMfa).toHaveBeenCalledTimes(1);
});

test.each([
  [401, "That code did not match"],
  [503, "Could not verify the code right now; try again"],
])("a %s %s stays on the code page with the message", async (status, detail) => {
  await toCodePage();
  mockVerifyMfa.mockRejectedValueOnce(httpError(status, detail));
  enterCode("000000");
  expect(await screen.findByTestId("login-error")).toHaveTextContent(detail);
  expect(where()).toBe("/login/verify");
  expect(screen.getByTestId("login-mfa")).toBeInTheDocument();
  expect(screen.getByTestId("login-submit")).toBeEnabled();
  enterCode("123456");
  await waitFor(() => expect(mockVerifyMfa).toHaveBeenLastCalledWith(CHALLENGE, "123456", true));
  await waitFor(() => expect(screen.getByTestId("landing")).toBeInTheDocument());
});

test.each([
  [401, "Sign in again"],
  [423, "Too many codes tried. Sign in again."],
])("a %s %s goes back to the sign-in page, which shows the message", async (status, detail) => {
  await toCodePage();
  mockVerifyMfa.mockRejectedValueOnce(httpError(status, detail));
  enterCode("111111");
  await waitFor(() => expect(where()).toBe("/login"));
  expect(screen.getByTestId("login-error")).toHaveTextContent(detail);
  expect(screen.getByTestId("login-email")).toBeInTheDocument();
  expect(screen.queryByTestId("login-mfa")).toBeNull();
  // One sign-in entry: Back reaches the page before sign-in.
  fireEvent.click(screen.getByText("Back proof"));
  await waitFor(() => expect(where()).toBe("/before"));
});
