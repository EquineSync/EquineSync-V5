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
  const { login, user } = useAuth();
  const [result, setResult] = React.useState(null);
  return (
    <div>
      <button data-testid="go" onClick={async () => setResult(await login("sup@equinesync.test", "pw"))}>go</button>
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
