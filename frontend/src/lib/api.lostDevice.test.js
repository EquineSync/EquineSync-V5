// FF-39-R009: when the server refuses this device's session, the client asks whether its owner reported it lost,
// and a yes clears what the app kept here before the sign-in page opens (lib/deviceClear.js).
import axios from "axios";
import * as loginReturn from "./loginReturn";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";
import { api, resumeLostDeviceClear, sessionIdentity, tokens } from "./api";
import * as deviceClear from "./deviceClear";
import { LOST_DEVICE_NOTICE, PROOF_KEY } from "./deviceClear";

const refusedSession = () => Object.assign(new Error("refresh refused"), { response: { status: 401 } });
const refusedRequest = async (config) => { throw { config, response: { status: 401 } }; };   // the session has ended

beforeEach(() => {
  localStorage.clear();
  sessionIdentity.set({ id: "person-a", barn_id: "barn-a" });
  tokens.set({ token: "token-a", refresh_token: "refresh-a" });
  localStorage.setItem("equine_write_queue_v1", JSON.stringify([{ id: "q1", kind: "daily_check" }]));
});
afterEach(() => jest.restoreAllMocks());

const serverSays = (clear) => jest.spyOn(axios, "post").mockImplementation(async (url) => {
  if (url.endsWith("/auth/refresh")) throw refusedSession();
  if (url.endsWith("/auth/device-clear")) return { data: { clear } };
  if (url.endsWith("/auth/device-clear/done")) return { data: { ok: true } };
  throw new Error(`unexpected ${url}`);
});

test("a device reported lost clears what it kept, confirms, and says why on the sign-in page", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const posts = serverSays(true);
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    await api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
    expect(posts.mock.calls.map(([url, body]) => [url.replace(/^.*\/api/, ""), body])).toEqual([
      ["/auth/refresh", { refresh_token: "refresh-a" }],
      ["/auth/device-clear", { refresh_token: "refresh-a" }],
      ["/auth/device-clear/done", { refresh_token: "refresh-a" }],
    ]);
    // Asked with a time limit: a stalled answer counts as none, and is asked again at the next start.
    expect(posts.mock.calls[1][2]).toEqual({ timeout: 10000 });
    expect(localStorage.getItem("equine_write_queue_v1")).toBeNull();
    expect(tokens.getRefresh()).toBeNull();
    expect(redirect).toHaveBeenCalledTimes(1);
    expect(redirect).toHaveBeenCalledWith(undefined, { notice: LOST_DEVICE_NOTICE });
  } finally { unregister(); }
});

test("a session ended for any other reason keeps what the device holds, locked, as before", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const posts = serverSays(false);
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    await api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
    expect(posts.mock.calls.map(([url]) => url.replace(/^.*\/api/, ""))).toEqual(["/auth/refresh", "/auth/device-clear"]);
    expect(localStorage.getItem("equine_write_queue_v1")).not.toBeNull();
    expect(tokens.getRefresh()).toBeNull();
    expect(redirect).toHaveBeenCalledWith();
  } finally { unregister(); }
});

test("asked with no answer, the device asks again at its next start", async () => {
  jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  jest.spyOn(axios, "post").mockImplementation(async (url) => {
    if (url.endsWith("/auth/refresh")) throw refusedSession();
    throw Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" });
  });
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    await api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
  } finally { unregister(); }
  expect(localStorage.getItem(PROOF_KEY)).toBe("refresh-a");
  expect(localStorage.getItem("equine_write_queue_v1")).not.toBeNull();

  jest.restoreAllMocks();
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const posts = serverSays(true);
  expect(await resumeLostDeviceClear()).toBe("cleared");
  expect(redirect).toHaveBeenCalledWith(undefined, { notice: LOST_DEVICE_NOTICE });
  expect(posts.mock.calls.map(([url]) => url.replace(/^.*\/api/, ""))).toEqual(["/auth/device-clear", "/auth/device-clear/done"]);
  expect(localStorage.length).toBe(0);
});

test("a newer sign-in made while the question was out keeps its session when the answer is no", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  let answer;
  jest.spyOn(axios, "post").mockImplementation((url) => {
    if (url.endsWith("/auth/refresh")) return Promise.reject(refusedSession());
    return new Promise((resolve) => { answer = resolve; });
  });
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    const outcome = api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
    for (let i = 0; i < 40 && !answer; i += 1) await Promise.resolve();
    expect(answer).toBeDefined();
    sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
    tokens.set({ token: "token-b", refresh_token: "refresh-b" });
    answer({ data: { clear: false } });
    await outcome;
    expect(tokens.getAccess()).toBe("token-b"); expect(tokens.getRefresh()).toBe("refresh-b");
    expect(redirect).not.toHaveBeenCalled();
  } finally { unregister(); }
});

test("a yes clears the device even after a sign-in made while the question was out", async () => {
  // The owner reported this device lost: whatever was signed in on it since is cleared with the rest.
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  let answer;
  jest.spyOn(axios, "post").mockImplementation((url) => {
    if (url.endsWith("/auth/refresh")) return Promise.reject(refusedSession());
    if (url.endsWith("/auth/device-clear/done")) return Promise.resolve({ data: { ok: true } });
    return new Promise((resolve) => { answer = resolve; });
  });
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    const outcome = api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
    for (let i = 0; i < 40 && !answer; i += 1) await Promise.resolve();
    tokens.set({ token: "token-b", refresh_token: "refresh-b" });
    answer({ data: { clear: true } });
    await outcome;
    expect(tokens.getRefresh()).toBeNull();
    expect(redirect).toHaveBeenCalledWith(undefined, { notice: LOST_DEVICE_NOTICE });
  } finally { unregister(); }
});

test("told to ask again, a refused device keeps its question, and a later report clears it at its next start", async () => {
  jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  jest.spyOn(axios, "post").mockImplementation(async (url) => {
    if (url.endsWith("/auth/refresh")) throw refusedSession();
    if (url.endsWith("/auth/device-clear")) return { data: { clear: false, ask_again: true } };
    throw new Error(`unexpected ${url}`);
  });
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    await api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
  } finally { unregister(); }
  expect(tokens.getRefresh()).toBeNull();
  expect(localStorage.getItem(PROOF_KEY)).toBe("refresh-a");
  expect(localStorage.getItem("equine_write_queue_v1")).not.toBeNull();

  jest.restoreAllMocks();
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  serverSays(true);
  expect(await resumeLostDeviceClear()).toBe("cleared");
  expect(redirect).toHaveBeenCalledWith(undefined, { notice: LOST_DEVICE_NOTICE });
  expect(localStorage.length).toBe(0);
});

test("the app's start and a sign-in waiting on it ask a kept question once", async () => {
  jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  tokens.clear();
  localStorage.setItem(PROOF_KEY, "refresh-a");
  let answer;
  const posts = jest.spyOn(axios, "post").mockImplementation((url) => {
    if (url.endsWith("/auth/device-clear")) return new Promise((resolve) => { answer = resolve; });
    throw new Error(`unexpected ${url}`);
  });
  const both = Promise.all([resumeLostDeviceClear(), resumeLostDeviceClear()]);
  for (let i = 0; i < 40 && !answer; i += 1) await Promise.resolve();
  answer({ data: { clear: false } });
  expect(await both).toEqual([false, false]);
  expect(posts.mock.calls.filter(([url]) => url.endsWith("/auth/device-clear"))).toHaveLength(1);
});

test("many requests waiting on one refused refresh ask the question once", async () => {
  jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const posts = serverSays(false);
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    await Promise.all(["/a", "/b", "/c", "/d"].map((path) => api.get(path, { adapter: refusedRequest }).catch((error) => error)));
    expect(posts.mock.calls.filter(([url]) => url.endsWith("/auth/device-clear"))).toHaveLength(1);
  } finally { unregister(); }
});

test("a clearing left incomplete opens the sign-in page without claiming the device was cleared", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  jest.spyOn(axios, "post").mockRejectedValue(refusedSession());
  jest.spyOn(deviceClear, "answerLostDevice").mockResolvedValue("incomplete");
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  try {
    await api.get("/invoices", { adapter: refusedRequest }).catch((error) => error);
    expect(tokens.getRefresh()).toBeNull();
    expect(redirect).toHaveBeenCalledTimes(1);
    expect(redirect).toHaveBeenCalledWith();
  } finally { unregister(); }
});
