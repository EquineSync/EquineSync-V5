// FF-39-R009: when the server refuses this device's session, the client asks whether its owner reported it lost,
// and a yes clears what the app kept here before the sign-in page opens (lib/deviceClear.js).
import axios from "axios";
import * as loginReturn from "./loginReturn";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";
import { api, resumeLostDeviceClear, sessionIdentity, tokens } from "./api";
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
  expect(await resumeLostDeviceClear()).toBe(true);
  expect(redirect).toHaveBeenCalledWith(undefined, { notice: LOST_DEVICE_NOTICE });
  expect(posts.mock.calls.map(([url]) => url.replace(/^.*\/api/, ""))).toEqual(["/auth/device-clear", "/auth/device-clear/done"]);
  expect(localStorage.length).toBe(0);
});
