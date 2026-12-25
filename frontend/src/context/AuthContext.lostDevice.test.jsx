// FF-39-R009: a lost-device question a device kept is answered before anyone signs in on it, and a sign-in ends it,
// so a later yes can never clear the next person's work. Runs the real AuthContext, api.js and deviceClear.js.
import React from "react";
import axios from "axios";
import { act, render, screen } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import * as loginReturn from "../lib/loginReturn";
import { LOST_DEVICE_NOTICE, PROOF_KEY } from "../lib/deviceClear";

jest.mock("../native/voiceSession", () => ({ startVoiceSessionSync: () => () => {} }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const b = { id: "b", full_name: "Casey", role: "barn_staff", barn_id: "barn-a" };
let auth, sent, answers, originalAdapter;
function Proof() { auth = useAuth(); return <p>{auth.loading ? "loading" : auth.user ? "in" : "out"}</p>; }
const ok = (config, data) => ({ data, status: 200, statusText: "OK", headers: {}, config });
const noAnswer = () => Object.assign(new Error("Network Error"), { isAxiosError: true });

beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  localStorage.setItem(PROOF_KEY, "refresh-of-the-lost-session");
  sent = []; answers = [];
  originalAdapter = api.defaults.adapter;
  api.defaults.adapter = async (config) => {
    sent.push(config.url);
    if (config.url === "/auth/login") return ok(config, { token: "access-b", refresh_token: "refresh-b", user: b });
    throw new Error(`unexpected ${config.url}`);
  };
  // The question goes without a session, through plain axios; each call takes the next answer.
  jest.spyOn(axios, "post").mockImplementation(async (url) => {
    sent.push(url.replace(/^.*\/api/, ""));
    const next = await answers.shift();
    if (next instanceof Error) throw next;
    return { data: next };
  });
});
afterEach(() => { api.defaults.adapter = originalAdapter; jest.restoreAllMocks(); });

const started = async () => { render(<AuthProvider><Proof /></AuthProvider>); await screen.findByText("out"); };

test("a question that got no answer at start is asked again before the next sign-in, which then goes on", async () => {
  answers = [noAnswer(), { clear: true }, { ok: true }];
  await started();
  await act(async () => { await auth.login("casey@example.test", "pw"); });
  const login = sent.indexOf("/auth/login");
  expect(sent.slice(0, login)).toEqual(["/auth/device-clear", "/auth/device-clear", "/auth/device-clear/done"]);
  expect(tokens.getRefresh()).toBe("refresh-b");
  expect(screen.getByText("in")).toBeVisible();
  expect(localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("a sign-in ends a question still unanswered, so it is never asked on the next person's session", async () => {
  answers = [noAnswer(), noAnswer()];
  await started();
  await act(async () => { await auth.login("casey@example.test", "pw"); });
  expect(tokens.getRefresh()).toBe("refresh-b");
  expect(localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("a session confirmed while the question waits for its answer stops the slower sign-in", async () => {
  let release;
  answers = [noAnswer()];
  await started();
  answers = [new Promise((resolve) => { release = resolve; })];
  let result;
  act(() => { result = auth.login("casey@example.test", "pw").catch((error) => error); });
  act(() => { tokens.set({ token: "access-c", refresh_token: "refresh-c" }); auth.setSession({ ...b, id: "c" }); });
  await act(async () => { release(noAnswer()); });
  expect((await result).message).toContain("session changed");
  expect(sent).not.toContain("/auth/login");
  expect(tokens.getRefresh()).toBe("refresh-c");
  // That sign-in ended the question, and the answer that came back after it did not keep it again.
  expect(localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("a yes that comes back after another session was confirmed still stops the slower sign-in", async () => {
  let release;
  answers = [noAnswer()];
  await started();
  answers = [new Promise((resolve) => { release = resolve; }), { ok: true }];
  let result;
  act(() => { result = auth.login("casey@example.test", "pw").catch((error) => error); });
  act(() => { tokens.set({ token: "access-c", refresh_token: "refresh-c" }); auth.setSession({ ...b, id: "c" }); });
  await act(async () => { release({ clear: true }); });
  expect((await result).message).toContain("session changed");
  expect(sent).not.toContain("/auth/login");
});

test("another tab's clearing signs this tab out with the reason, and clears this tab's session storage", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  answers = [noAnswer()];
  await started();
  sessionStorage.setItem("equine_today_filter", "mine");
  act(() => { window.dispatchEvent(new StorageEvent("storage", { key: "equine_token", storageArea: localStorage })); });
  expect(redirect).not.toHaveBeenCalled();   // one key changed elsewhere is not a clearing
  act(() => { window.dispatchEvent(new StorageEvent("storage", { key: null, storageArea: localStorage })); });
  expect(redirect).toHaveBeenCalledTimes(1);
  expect(redirect).toHaveBeenCalledWith(undefined, { notice: LOST_DEVICE_NOTICE });
  expect(sessionStorage.getItem("equine_today_filter")).toBeNull();
});

test("signing up or accepting an invitation ends a kept question too", async () => {
  answers = [noAnswer()];
  await started();
  expect(localStorage.getItem(PROOF_KEY)).toBe("refresh-of-the-lost-session");
  act(() => { tokens.set({ token: "access-c", refresh_token: "refresh-c" }); auth.setSession({ ...b, id: "c" }); });
  expect(localStorage.getItem(PROOF_KEY)).toBeNull();
});
