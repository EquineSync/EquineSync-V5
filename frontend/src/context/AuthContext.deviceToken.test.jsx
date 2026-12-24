// P01-C integration limit (Codex R-415-02): the shared AuthContext.login forwards a device token saved by an
// earlier "remember this device" choice, and when the server accepts it no second factor is asked. The admin
// sign-in page never creates such a token (it passes remember_device=false), but it does not suppress one that
// exists. Whether a platform role may skip the code at all is policy (D-03 / P01-D), not decided here.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  tokens: { getAccess: jest.fn(() => null), getRefresh: jest.fn(() => null), set: jest.fn(), clear: jest.fn() },
  activeBarn: { clear: jest.fn() },
  sessionIdentity: { set: jest.fn(), get: jest.fn(() => null) },
}));
jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn() }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn() }));
jest.mock("../lib/analytics", () => ({
  EVENTS: { LOGIN_STARTED: "ls", LOGIN_FAILED: "lf", LOGIN_SUCCEEDED: "lok", LOGOUT_CLICKED: "lo" },
  resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn(),
}));
import { api, tokens } from "../lib/api";
import { AuthProvider, useAuth } from "./AuthContext";

const SESSION = { token: "access-synthetic", refresh_token: "refresh-synthetic",
                  user: { id: "u-sup", email: "sup@equinesync.test", role: "horse_owner", platform_role: "support_admin" } };

function Probe() {
  const { login, loginWithGoogle, verifyMfa, user } = useAuth();
  const [result, setResult] = React.useState(null);
  return (
    <div>
      <button data-testid="go" onClick={async () => setResult(await login("sup@equinesync.test", "pw"))}>go</button>
      <button data-testid="mfa" onClick={async () => { try { setResult(await verifyMfa("challenge", "123456")); } catch { setResult("stale"); } }}>Verify</button>
      <button data-testid="google" onClick={async () => { try { setResult(await loginWithGoogle("synthetic-id-token", "synthetic-nonce")); } catch { setResult("stale"); } }}>Google</button>
      <div data-testid="result">{result ? JSON.stringify(result) : ""}</div>
      <div data-testid="user">{user ? user.id : ""}</div>
    </div>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
});

test("a saved device token is forwarded with the credentials and, if accepted, no code is asked", async () => {
  localStorage.setItem("equine_mfa_device", "device-synthetic");
  api.post.mockResolvedValue({ data: SESSION });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("go"));
  await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("u-sup"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/auth/login", { email: "sup@equinesync.test", password: "pw", device_token: "device-synthetic" });
  expect(api.post).not.toHaveBeenCalledWith("/auth/mfa/verify", expect.anything());
  expect(tokens.set).toHaveBeenCalledWith({ token: "access-synthetic", refresh_token: "refresh-synthetic" });
});

test("without a saved device token the credentials go alone and a challenge is returned to the caller", async () => {
  api.post.mockResolvedValue({ data: { mfa_required: true, challenge: "chal-1", expires_in_seconds: 300 } });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("go"));
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent('"mfa_required":true'));
  expect(api.post).toHaveBeenCalledWith("/auth/login", { email: "sup@equinesync.test", password: "pw" });
  expect(tokens.set).not.toHaveBeenCalled();
  expect(screen.getByTestId("user")).toHaveTextContent("");
});

test("Google uses the same remembered device and MFA contract without creating an early session", async () => {
  localStorage.setItem("equine_mfa_device", "device-synthetic");
  api.post.mockResolvedValue({ data: { mfa_required: true, challenge: "google-mfa" } });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("google"));
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("google-mfa"));
  expect(api.post).toHaveBeenCalledWith("/auth/google/login", {
    credential: "synthetic-id-token", nonce: "synthetic-nonce", device_token: "device-synthetic",
  });
  expect(tokens.set).not.toHaveBeenCalled();
});

test("a late Google response cannot replace a newer password session", async () => {
  let settleGoogle;
  api.post.mockImplementationOnce(() => new Promise(resolve => { settleGoogle = resolve; }))
    .mockResolvedValueOnce({ data: SESSION });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("google"));
  await waitFor(() => expect(settleGoogle).toBeDefined());
  fireEvent.click(screen.getByTestId("go"));
  await waitFor(() => expect(screen.getByTestId("user")).toHaveTextContent("u-sup"));
  settleGoogle({ data: { ...SESSION, user: { id: "stale-user" } } });
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("stale"));
  expect(tokens.set).toHaveBeenCalledTimes(1);
});

test("a completed factor cannot overwrite a session installed by another tab before its storage event", async () => {
  let finish;
  api.post.mockResolvedValueOnce({ data: { mfa_required: true, challenge: "challenge" } })
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("google"));
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("challenge"));
  fireEvent.click(screen.getByTestId("mfa"));
  await waitFor(() => expect(finish).toBeDefined());
  tokens.getAccess.mockReturnValue("another-access-token");
  try {
    finish({ data: { ...SESSION, device_token: "stale-device-proof" } });
    await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("stale"));
    expect(tokens.set).not.toHaveBeenCalled();
    expect(localStorage.getItem("equine_mfa_device")).toBeNull();
  } finally { tokens.getAccess.mockReturnValue(null); }
});

test("a Google challenge from before a cross-tab session change cannot submit its MFA code", async () => {
  api.post.mockResolvedValueOnce({ data: { mfa_required: true, challenge: "challenge" } })
    .mockResolvedValueOnce({ data: { ...SESSION, device_token: "stale-device-proof" } });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("google"));
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("challenge"));
  tokens.getAccess.mockReturnValue("new-session");
  try {
    fireEvent.click(screen.getByTestId("mfa"));
    await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("stale"));
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(tokens.set).not.toHaveBeenCalled();
    expect(localStorage.getItem("equine_mfa_device")).toBeNull();
  } finally { tokens.getAccess.mockReturnValue(null); }
});

// Sitting 15: the challenge's can_remember_device reaches the sign-in screen when the server sends it, and is
// left out when it does not (an older server), so the screen keeps its box.
test.each([[false], [true]])("a challenge passes on can_remember_device=%s", async (can) => {
  api.post.mockResolvedValue({ data: { mfa_required: true, challenge: "chal-r", expires_in_seconds: 300, can_remember_device: can } });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("go"));
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("chal-r"));
  expect(JSON.parse(screen.getByTestId("result").textContent)).toEqual({ mfa_required: true, challenge: "chal-r", can_remember_device: can });
});

test("a challenge from a server that sends no can_remember_device passes on none", async () => {
  api.post.mockResolvedValue({ data: { mfa_required: true, challenge: "chal-old", expires_in_seconds: 300 } });
  render(<AuthProvider><Probe /></AuthProvider>);
  fireEvent.click(screen.getByTestId("go"));
  await waitFor(() => expect(screen.getByTestId("result")).toHaveTextContent("chal-old"));
  expect(JSON.parse(screen.getByTestId("result").textContent)).toEqual({ mfa_required: true, challenge: "chal-old" });
});
