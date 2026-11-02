// Sign-out on the native shell turns this device's push off through the real
// request barrier (api.js) and the real pushRegistration, then ends the session.
import React from "react";
import axios, { AxiosError } from "axios";
import { act, render, screen } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";

jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => true, nativePlatform: () => "ios" }));
// Declared virtual like nativePluginLoaders.test.js, so the two files never share one module record.
jest.mock("@capacitor-firebase/messaging", () => ({ FirebaseMessaging: { deleteToken: jest.fn(async () => {}) } }), { virtual: true });
jest.mock("../native/voiceSession", () => ({ startVoiceSessionSync: () => () => {} }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const a = { id: "a", full_name: "Bailey", role: "barn_owner", barn_id: "barn-a" };
let auth;
function Proof() { auth = useAuth(); if (auth.loading) return <p>loading</p>; return <p>{auth.user ? "in" : "out"}</p>; }

let sent, expired, duringDisable, stalled, originalAdapter;
const ok = (config, data) => ({ data, status: 200, statusText: "OK", headers: {}, config });
const unauthorized = config => new AxiosError("expired", "ERR_BAD_REQUEST", config, null, { status: 401, data: {}, headers: {}, config });
beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-a", refresh_token: "refresh-a" });
  sent = []; expired = false; duringDisable = null; stalled = false;
  originalAdapter = api.defaults.adapter;
  api.defaults.adapter = async (config) => {
    sent.push({ url: config.url, auth: config.headers?.Authorization, body: config.data ? JSON.parse(config.data) : null });
    if (config.url === "/auth/me") return ok(config, a);
    if (config.url === "/notifications/push-token/disable") {
      if (expired && config.headers?.Authorization === "Bearer access-a") throw unauthorized(config);
      if (stalled) return new Promise(() => {});
      if (duringDisable) await duringDisable(config);
      return ok(config, { ok: true, disabled_count: 1 });
    }
    if (config.url === "/auth/logout") return ok(config, { ok: true });
    throw new Error(`unexpected ${config.url}`);
  };
  // The token refresh goes through plain axios.
  jest.spyOn(axios, "post").mockImplementation(async (url) => {
    sent.push({ url });
    return { data: { token: "access-a2", refresh_token: "refresh-a2", user: a } };
  });
});
afterEach(() => { jest.useRealTimers(); api.defaults.adapter = originalAdapter; jest.restoreAllMocks(); });

const signedIn = async () => { render(<AuthProvider><Proof /></AuthProvider>); await screen.findByText("in"); };
const disables = () => sent.filter(r => r.url === "/notifications/push-token/disable");

test("the disable call passes the request barrier and sign-out completes", async () => {
  await signedIn();
  let result; await act(async () => { result = await auth.logout(); });
  expect(disables()).toEqual([expect.objectContaining({ auth: "Bearer access-a" })]);
  expect(result).toBe(true);
  expect(tokens.getAccess()).toBeNull(); expect(screen.getByText("out")).toBeVisible();
});

test("an expired access token is refreshed during the disable and sign-out still completes, revoking the live refresh token", async () => {
  await signedIn();
  expired = true;
  let result; await act(async () => { result = await auth.logout(); });
  expect(disables().map(r => r.auth)).toEqual(["Bearer access-a", "Bearer access-a2"]);
  expect(result).toBe(true);
  expect(tokens.getAccess()).toBeNull(); expect(sessionIdentity.get()).toBeNull();
  expect(sent.find(r => r.url === "/auth/logout")?.body).toEqual({ refresh_token: "refresh-a2" });
});

test("another tab signing in during the disable abandons this sign-out without clearing that sign-in", async () => {
  await signedIn();
  duringDisable = () => { localStorage.setItem("equine_token", "access-b"); localStorage.setItem("equine_refresh_token", "refresh-b"); };
  let result; await act(async () => { result = await auth.logout(); });
  expect(result).toBe(false);
  expect(tokens.getAccess()).toBe("access-b");
  expect(sent.some(r => r.url === "/auth/logout")).toBe(false);
});

test("a disable call that never answers cannot hold sign-out open", async () => {
  await signedIn();
  stalled = true;
  jest.useFakeTimers();
  let result;
  const pending = auth.logout().then(value => { result = value; });
  // Step the clock (Jest 27 has no async timer advance), letting promises settle between steps.
  for (let step = 0; step < 30 && result === undefined; step += 1) {
    await act(async () => { jest.advanceTimersByTime(1000); for (let i = 0; i < 10; i += 1) await Promise.resolve(); });
  }
  await act(async () => { await pending; });
  expect(result).toBe(true);
  expect(tokens.getAccess()).toBeNull();
});

test("a same-person account refresh during the expired-token disable does not abandon sign-out", async () => {
  await signedIn();
  expired = true;
  duringDisable = async () => { await auth.refreshMe(); };
  let result; await act(async () => { result = await auth.logout(); });
  expect(result).toBe(true);
  expect(tokens.getAccess()).toBeNull(); expect(sessionIdentity.get()).toBeNull();
  expect(sent.find(r => r.url === "/auth/logout")?.body).toEqual({ refresh_token: "refresh-a2" });
});

