import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Account from "./Account";
import { api } from "../lib/api";

let mockUser = { id: "one", role: "barn_manager" };
let mockVersion = 1;
jest.mock("../lib/api", () => ({
  activeBarn: jest.requireActual("../lib/api").activeBarn,
  subscribeAuthorityChanges: jest.requireActual("../lib/api").subscribeAuthorityChanges,
  api: { get: jest.fn(), post: jest.fn() },
  tokens: { getAccess: () => "test-token" },
  sessionIdentity: { version: () => mockVersion, get: () => ({ userId: mockUser.id }), credentialsCurrent: () => true },
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../components/SessionsCard", () => () => null);
jest.mock("../components/MfaCard", () => () => null);
jest.mock("../components/ReferralCard", () => () => null);
jest.mock("../native/googleAccountSignIn", () => ({ signInWithGoogleOnIOS: jest.fn() }));

let callback;
let linked;
const account = () => <MemoryRouter><Account /></MemoryRouter>;
beforeEach(() => {
  jest.clearAllMocks();
  linked = false;
  mockUser = { id: "one", role: "barn_manager" };
  mockVersion = 1;
  api.get.mockImplementation(async url => ({ data: url.endsWith("/config") ? { client_id: "web-id" } : { linked } }));
  api.post.mockImplementation(async url => {
    if (url.endsWith("/challenge")) return { data: { client_id: "web-id", nonce: "test-nonce" } };
    linked = url.endsWith("/link");
    return { data: { linked } };
  });
  window.google = { accounts: { id: {
    initialize: options => { callback = options.callback; },
    renderButton: jest.fn(node => { node.textContent = "Mock Google account chooser"; }),
  } } };
});
afterEach(() => { delete window.google; });

async function startLink() {
  const start = await screen.findByRole("button", { name: "Link Google account" });
  expect(start).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Current EquineSync password"), { target: { value: "synthetic-password" } });
  fireEvent.click(start);
  await screen.findByText("Mock Google account chooser");
}

test("the account holder confirms their password, explicitly links, then unlinks with a fresh password", async () => {
  render(account());
  await startLink();
  const config = expect.objectContaining({ _expectedUser: "one", _expectedSessionVersion: 1 });
  expect(api.post).toHaveBeenCalledWith("/auth/google/link/challenge", { password: "synthetic-password" }, config);
  await act(async () => callback({ credential: "synthetic-credential" }));
  expect(api.post).toHaveBeenCalledWith("/auth/google/link", { nonce: "test-nonce", credential: "synthetic-credential" }, config);
  const unlink = await screen.findByRole("button", { name: "Unlink Google account" });
  expect(unlink).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Current EquineSync password"), { target: { value: "fresh-password" } });
  fireEvent.click(unlink);
  await screen.findByRole("button", { name: "Link Google account" });
  expect(api.post).toHaveBeenCalledWith("/auth/google/unlink", { password: "fresh-password" }, config);
});

test("a previous account's chooser cannot link after a holder change", async () => {
  const view = render(account());
  await startLink();
  const stale = callback;
  mockUser = { ...mockUser, id: "two" }; mockVersion++;
  view.rerender(account());
  await waitFor(() => expect(screen.getByRole("button", { name: "Link Google account" })).toBeDisabled());
  await act(async () => stale({ credential: "synthetic-credential" }));
  expect(api.post.mock.calls.map(([url]) => url)).not.toContain("/auth/google/link");
});

test("a platform-account challenge opens the existing authenticator step before any provider proof", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 403, headers: { "x-privileged-session": "step_up_required" } } });
  render(account());
  const start = await screen.findByRole("button", { name: "Link Google account" });
  fireEvent.change(screen.getByLabelText("Current EquineSync password"), { target: { value: "synthetic-password" } });
  fireEvent.click(start);
  expect(await screen.findByRole("dialog")).toHaveAccessibleName("Confirm your authenticator code");
  expect(window.google.accounts.id.renderButton).not.toHaveBeenCalled();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the holder can unlink even when Google sign-in is disabled", async () => {
  linked = true;
  api.get.mockImplementation(async url => ({ data: url.endsWith("/config") ? { client_id: null } : { linked } }));
  render(account());
  expect(await screen.findByRole("button", { name: "Unlink Google account" })).toBeDisabled();
});

test("repeated provider callbacks submit the link once", async () => {
  render(account());
  await startLink();
  const chosen = callback;
  await act(async () => {
    await Promise.all([chosen({ credential: "first" }), chosen({ credential: "second" })]);
  });
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/google/link")).toHaveLength(1);
});
