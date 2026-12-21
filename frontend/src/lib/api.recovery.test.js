import axios from "axios";
import * as loginReturn from "./loginReturn";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";
import { api, activeBarn, sessionIdentity, tokens } from "./api";
const response = (config) => ({ data: {}, status: 200, statusText: "OK", headers: {}, config });
beforeEach(() => { localStorage.clear(); sessionIdentity.set({ id: "person-a", barn_id: "barn-a" }); tokens.set({ token: "token-a", refresh_token: "refresh-a" }); });
afterEach(() => jest.restoreAllMocks());
test("same-barn account change rejects a queued request before its adapter runs", async () => {
  const adapter = jest.fn(async (config) => response(config)); sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
  const stopped = api.post("/safe-fixture", {}, { adapter, _expectedUser: "person-a", _expectedBarn: "barn-a" });
  await expect(stopped).rejects.toThrow("another session");
  await expect(stopped).rejects.toMatchObject({ notSent: true });
  expect(adapter).not.toHaveBeenCalled();
});
test("active-barn change rejects a queued request before its adapter runs", async () => {
  const adapter = jest.fn(async (config) => response(config)); activeBarn.set("barn-b");
  await expect(api.post("/safe-fixture", {}, { adapter, _expectedUser: "person-a", _expectedBarn: "barn-a" })).rejects.toThrow("another active barn");
  expect(adapter).not.toHaveBeenCalled();
});
test("an old refresh response cannot replace new-session tokens or replay its request", async () => {
  let resolveRefresh;
  const refreshing = jest.spyOn(axios, "post").mockImplementation(() => new Promise((resolve) => { resolveRefresh = resolve; }));
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const request = api.post("/safe-fixture", {}, { adapter, _expectedUser: "person-a", _expectedBarn: "barn-a" });
  // Attach rejection handler before resolving the deliberately delayed refresh.
  const outcome = request.catch((error) => error);
  for (let i = 0; i < 10 && !refreshing.mock.calls.length; i += 1) await Promise.resolve();
  expect(refreshing).toHaveBeenCalledTimes(1);
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" }); tokens.set({ token: "token-b", refresh_token: "refresh-b" });
  resolveRefresh({ data: { token: "old-refreshed-token", refresh_token: "old-refreshed-refresh" } });
  expect((await outcome).message).toContain("session changed");
  expect(tokens.getAccess()).toBe("token-b"); expect(tokens.getRefresh()).toBe("refresh-b"); expect(adapter).toHaveBeenCalledTimes(1);
});

test("ordinary domain requests capture their author before a 401 retry", async () => {
  let resolveRefresh;
  const refreshing = jest.spyOn(axios, "post").mockImplementation(() => new Promise((resolve) => { resolveRefresh = resolve; }));
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const outcome = api.post("/invoices", { lines: [] }, { adapter }).catch((error) => error);
  for (let i = 0; i < 10 && !refreshing.mock.calls.length; i += 1) await Promise.resolve();
  expect(adapter.mock.calls[0][0]._expectedUser).toBe("person-a");
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" }); tokens.set({ token: "token-b", refresh_token: "refresh-b" });
  resolveRefresh({ data: { token: "old-token" } });
  expect((await outcome).message).toContain("session changed"); expect(adapter).toHaveBeenCalledTimes(1);
});
test("another tab changing the token cannot use stale in-memory authority", async () => {
  localStorage.setItem("equine_token", "other-person-token");
  const adapter = jest.fn(async (config) => response(config));
  const stopped = api.post("/invoices", {}, { adapter });
  await expect(stopped).rejects.toThrow("another tab");
  await expect(stopped).rejects.toMatchObject({ notSent: true });
  expect(adapter).not.toHaveBeenCalled(); expect(sessionIdentity.get()).toBeNull();
});

test("a detected external token change blocks every later domain request until current identity is validated", async () => {
  localStorage.setItem("equine_token", "other-person-token");
  const adapter = jest.fn(async (config) => response(config));
  await expect(api.get("/private-fixture", { adapter })).rejects.toThrow(/another tab|confirm/);
  const stopped = api.post("/invoices", { lines: [] }, { adapter });
  await expect(stopped).rejects.toThrow(/confirm/i);
  await expect(stopped).rejects.toMatchObject({ notSent: true });
  expect(adapter).not.toHaveBeenCalled();
  expect(tokens.getAccess()).toBe("other-person-token");
});

test("a delayed domain response cannot reach old UI after storage credentials changed", async () => {
  let finish;
  const adapter = jest.fn((config) => new Promise(resolve => { finish = () => resolve(response(config)); }));
  const outcome = api.get("/private-fixture", { adapter }).catch(error => error);
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  localStorage.setItem("equine_token", "other-person-token");
  finish();
  expect((await outcome).message).toMatch(/earlier session|confirm/);
});

test("clearing memory identity cannot reattach an existing token to a later unscoped command", async () => {
  sessionIdentity.set(null);
  const adapter = jest.fn(async config => response(config));
  await expect(api.post("/invoices", {}, { adapter })).rejects.toThrow(/confirm/i);
  expect(adapter).not.toHaveBeenCalled();
  const ticket = sessionIdentity.beginValidation();
  expect(sessionIdentity.validationCurrent(ticket)).toBe(true);
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
  await api.get("/current-private-fixture", { adapter });
  expect(adapter).toHaveBeenCalledTimes(1);
  expect(adapter.mock.calls[0][0]._expectedUser).toBe("person-b");
});

test("a response from a prior person is not delivered to the new session", async () => {
  let finish; const adapter = jest.fn((config) => new Promise((resolve) => { finish = () => resolve(response(config)); }));
  const outcome = api.get("/private-fixture", { adapter }).catch((error) => error);
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" }); tokens.set({ token: "token-b" }); finish();
  expect((await outcome).message).toContain("earlier session");
});

test("a delayed domain reply from the same actor's prior validation is not delivered after revalidation", async () => {
  let finish; const adapter = jest.fn(config => new Promise(resolve => { finish = () => resolve(response(config)); }));
  const outcome = api.get("/private-fixture", { adapter }).catch(error => error);
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  const earlierVersion = adapter.mock.calls[0][0]._expectedSessionVersion;
  sessionIdentity.set({ id: "person-a", barn_id: "barn-a" });
  expect(sessionIdentity.version()).not.toBe(earlierVersion);
  finish();
  expect((await outcome).message).toContain("earlier session");
});

test("ordinary token rotation keeps a current domain request's confirmation version", async () => {
  let finish; const adapter = jest.fn(config => new Promise(resolve => { finish = () => resolve(response(config)); }));
  const outcome = api.get("/private-fixture", { adapter });
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  tokens.set({ token: "rotated-a", refresh_token: "rotated-refresh-a" });
  finish();
  expect((await outcome).status).toBe(200);
});

test("a new session starts its own refresh instead of waiting on an earlier account's pending refresh", async () => {
  const flights = [];
  const refreshing = jest.spyOn(axios, "post").mockImplementation(() => new Promise(resolve => { flights.push(resolve); }));
  const oldAdapter = jest.fn(async config => { throw { config, response: { status: 401 } }; });
  const oldOutcome = api.get("/old-private-fixture", { adapter: oldAdapter }).catch(error => error);
  for (let i = 0; i < 15 && flights.length < 1; i += 1) await Promise.resolve();
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" }); tokens.set({ token: "token-b", refresh_token: "refresh-b" });
  const newAdapter = jest.fn(async config => {
    if (!config._retried) throw { config, response: { status: 401 } };
    return { ...response(config), data: { id: "person-b" } };
  });
  const newOutcome = api.get("/auth/me", { adapter: newAdapter }).catch(error => error);
  for (let i = 0; i < 20 && flights.length < 2; i += 1) await Promise.resolve();
  const count = refreshing.mock.calls.length;
  // Drain both branches even on the pre-fix failure so the suite leaves no
  // unresolved global refresh promise behind.
  if (flights[1]) flights[1]({ data: { token: "b-rotated", refresh_token: "b-refresh-rotated" } });
  flights[0]({ data: { token: "a-stale", refresh_token: "a-refresh-stale" } });
  const newer = await newOutcome; await oldOutcome;
  expect(count).toBe(2);
  expect(newer.data).toEqual({ id: "person-b" });
  expect(tokens.getAccess()).toBe("b-rotated");
  expect(oldAdapter).toHaveBeenCalledTimes(1);
});


// A write with no command key (_renewOnly) is renewed for after a 401, and never sent again.
test("a renew-only write refused with a 401: one renewal, refused as it was and marked renewed, not sent again", async () => {
  const refreshing = jest.spyOn(axios, "post").mockResolvedValue({ data: { token: "token-a2", refresh_token: "refresh-a2" } });
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const outcome = await api.post("/renew-only-fixture", {}, { adapter, _renewOnly: true }).catch((error) => error);
  expect(outcome).toMatchObject({ renewed: true, response: { status: 401 } });
  expect(refreshing).toHaveBeenCalledTimes(1);
  expect(adapter).toHaveBeenCalledTimes(1);
  expect(tokens.getAccess()).toBe("token-a2");
  // The press that sends it again is a new request: sent once, with the renewed token, and still for the same session.
  const again = jest.fn(async (config) => response(config));
  await api.post("/renew-only-fixture", {}, { adapter: again, _renewOnly: true, _expectedSessionVersion: sessionIdentity.version() });
  expect(again).toHaveBeenCalledTimes(1);
  expect(again.mock.calls[0][0].headers.Authorization).toBe("Bearer token-a2");
  const earlier = sessionIdentity.version() - 1;
  await expect(api.post("/renew-only-fixture", {}, { adapter: again, _renewOnly: true, _expectedSessionVersion: earlier }))
    .rejects.toMatchObject({ notSent: true });
  expect(again).toHaveBeenCalledTimes(1);
});

test("a renew-only write whose renewal the server refuses ends at sign-in, unmarked, and is not sent again", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const failure = Object.assign(new Error("refresh expired"), { response: { status: 401 } });
  jest.spyOn(axios, "post").mockRejectedValue(failure);
  const unregister = registerRecoveryLifecycle({ seal: jest.fn(async () => true) });
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  try {
    const outcome = await api.post("/renew-only-fixture", {}, { adapter, _renewOnly: true }).catch((error) => error);
    expect(outcome).toBe(failure);
    expect(outcome.renewed).toBeUndefined();
    expect(redirect).toHaveBeenCalledTimes(1);
    expect(adapter).toHaveBeenCalledTimes(1);
    expect(tokens.getAccess()).toBeNull();
  } finally { unregister(); }
});

test("failed refresh seals private work, clears expired credentials and preserves the sign-in target without replay", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  // An expired refresh is the server refusing it (401), not a lost reply.
  const failure = Object.assign(new Error("refresh expired"), { response: { status: 401 } });
  jest.spyOn(axios, "post").mockRejectedValue(failure);
  let finishSeal;
  const seal = jest.fn(() => new Promise((resolve) => { finishSeal = resolve; }));
  const unregister = registerRecoveryLifecycle({ seal });
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  try {
    const outcome = api.get("/invoices", { adapter }).catch((error) => error);
    for (let i = 0; i < 20 && !finishSeal; i += 1) await Promise.resolve();
    expect(seal).toHaveBeenCalledTimes(1);
    expect(redirect).not.toHaveBeenCalled();
    expect(tokens.getAccess()).toBe("token-a");
    finishSeal(true);
    expect(await outcome).toBe(failure);
    expect(tokens.getAccess()).toBeNull(); expect(tokens.getRefresh()).toBeNull();
    expect(sessionIdentity.get()).toBeNull();
    expect(redirect).toHaveBeenCalledTimes(1);
    expect(adapter).toHaveBeenCalledTimes(1);
  } finally { unregister(); }
});

test("an old failed refresh cannot clear a later sign-in or redirect its page", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  let failRefresh;
  const refreshing = jest.spyOn(axios, "post").mockImplementation(() => new Promise((_, reject) => { failRefresh = reject; }));
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const outcome = api.get("/invoices", { adapter }).catch((error) => error);
  for (let i = 0; i < 20 && !refreshing.mock.calls.length; i += 1) await Promise.resolve();
  expect(refreshing).toHaveBeenCalledTimes(1);
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
  tokens.set({ token: "token-b", refresh_token: "refresh-b" });
  failRefresh(new Error("old refresh expired"));
  expect((await outcome).message).toContain("session changed");
  expect(tokens.getAccess()).toBe("token-b"); expect(tokens.getRefresh()).toBe("refresh-b");
  expect(sessionIdentity.get()?.userId).toBe("person-b");
  expect(redirect).not.toHaveBeenCalled(); expect(adapter).toHaveBeenCalledTimes(1);
});

test("a sign-in that arrives while expired private work seals is not cleared or redirected", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  // An expired refresh is the server refusing it (401), not a lost reply.
  const failure = Object.assign(new Error("refresh expired"), { response: { status: 401 } });
  jest.spyOn(axios, "post").mockRejectedValue(failure);
  let finishSeal;
  const unregister = registerRecoveryLifecycle({ seal: () => new Promise((resolve) => { finishSeal = resolve; }) });
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  try {
    const outcome = api.get("/invoices", { adapter }).catch((error) => error);
    for (let i = 0; i < 20 && !finishSeal; i += 1) await Promise.resolve();
    expect(finishSeal).toBeDefined();
    sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
    tokens.set({ token: "token-b", refresh_token: "refresh-b" });
    finishSeal(true);
    expect(await outcome).toBe(failure);
    expect(tokens.getAccess()).toBe("token-b"); expect(tokens.getRefresh()).toBe("refresh-b");
    expect(sessionIdentity.get()?.userId).toBe("person-b");
    expect(redirect).not.toHaveBeenCalled(); expect(adapter).toHaveBeenCalledTimes(1);
  } finally { unregister(); }
});

test("a token refresh that gets no answer keeps the session and does not send anyone to sign-in", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  jest.spyOn(axios, "post").mockRejectedValue(Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" }));
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const outcome = await api.get("/invoices", { adapter }).catch((error) => error);
  expect(outcome.response).toBeUndefined();
  expect(tokens.getAccess()).toBe("token-a"); expect(tokens.getRefresh()).toBe("refresh-a");
  expect(sessionIdentity.get()?.userId).toBe("person-a"); expect(redirect).not.toHaveBeenCalled();
});

test("a refused token refresh ends the session", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  jest.spyOn(axios, "post").mockRejectedValue(Object.assign(new Error("Request failed with status code 401"), { response: { status: 401 } }));
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  await api.get("/invoices", { adapter }).catch((error) => error);
  expect(tokens.getAccess()).toBeNull(); expect(sessionIdentity.get()).toBeNull(); expect(redirect).toHaveBeenCalled();
});

test("the credentials' owner survives a page hide and a refresh, and is forgotten when the credentials change", () => {
  expect(sessionIdentity.boundUser()).toBe("person-a");
  sessionIdentity.invalidate(false);
  expect(sessionIdentity.boundUser()).toBe("person-a");
  tokens.set({ token: "token-a2", refresh_token: "refresh-a2" });
  expect(sessionIdentity.boundUser()).toBe("person-a");
  localStorage.setItem("equine_token", "other-tab-token");
  expect(sessionIdentity.boundUser()).toBeNull();
  tokens.clear();
  expect(sessionIdentity.boundUser()).toBeNull();
});

test("a refresh never rotates credentials another tab wrote during a check", async () => {
  const post = jest.spyOn(axios, "post");
  sessionIdentity.beginValidation();
  localStorage.setItem("equine_token", "token-b"); localStorage.setItem("equine_refresh_token", "refresh-b");
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const outcome = await api.get("/auth/me", { adapter }).catch((error) => error);
  expect(post).not.toHaveBeenCalled();
  expect(outcome.sessionChanged).toBe(true);
  expect(sessionIdentity.boundUser()).toBeNull();
  expect(tokens.getAccess()).toBe("token-b"); expect(tokens.getRefresh()).toBe("refresh-b");
});

test("a refresh answered for a different person drops the owner and holds requests", async () => {
  jest.spyOn(axios, "post").mockResolvedValue({ data: { token: "token-x", refresh_token: "refresh-x", user: { id: "person-b" } } });
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  const outcome = await api.get("/invoices", { adapter }).catch((error) => error);
  expect(outcome.sessionChanged).toBe(true);
  expect(sessionIdentity.boundUser()).toBeNull(); expect(sessionIdentity.get()).toBeNull();
  expect(adapter).toHaveBeenCalledTimes(1);
});

test("a refresh refused with 403 ends the session", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  jest.spyOn(axios, "post").mockRejectedValue(Object.assign(new Error("Request failed with status code 403"), { response: { status: 403 } }));
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  await api.get("/invoices", { adapter }).catch((error) => error);
  expect(tokens.getAccess()).toBeNull(); expect(sessionIdentity.get()).toBeNull(); expect(redirect).toHaveBeenCalled();
});


test("a refresh refused because a guardian now manages this login sends that reason to sign-in (founder answer 13)", async () => {
  const { GUARDIAN_MANAGED_MESSAGE } = require("./guardianManaged");
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const failure = Object.assign(new Error("guardian managed"), { response: { status: 401, data: { detail: GUARDIAN_MANAGED_MESSAGE } } });
  jest.spyOn(axios, "post").mockRejectedValue(failure);
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  expect(await api.get("/invoices", { adapter }).catch((error) => error)).toBe(failure);
  expect(redirect).toHaveBeenCalledWith(undefined, { notice: GUARDIAN_MANAGED_MESSAGE });
});

test("any other refused refresh goes to sign-in with no reason shown", async () => {
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const failure = Object.assign(new Error("ended"), { response: { status: 401, data: { detail: "Session ended" } } });
  jest.spyOn(axios, "post").mockRejectedValue(failure);
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401 } }; });
  await api.get("/invoices", { adapter }).catch((error) => error);
  expect(redirect).toHaveBeenCalledWith();
});

test("with no refresh token stored, a 401 saying a guardian manages this login still sends that reason to sign-in", async () => {
  const { GUARDIAN_MANAGED_MESSAGE } = require("./guardianManaged");
  tokens.clear(); tokens.set({ token: "token-a" });   // a session with no refresh token stored
  expect(tokens.getRefresh()).toBeFalsy();
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const refreshing = jest.spyOn(axios, "post");
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401, data: { detail: GUARDIAN_MANAGED_MESSAGE } } }; });
  await api.get("/invoices", { adapter }).catch((error) => error);
  expect(refreshing).not.toHaveBeenCalled();
  expect(redirect).toHaveBeenCalledWith(undefined, { notice: GUARDIAN_MANAGED_MESSAGE });
  expect(tokens.getAccess()).toBeNull(); expect(sessionIdentity.get()).toBeNull();
});

test("with no refresh token stored, any other 401 is left to the caller as before", async () => {
  tokens.clear(); tokens.set({ token: "token-a" });   // a session with no refresh token stored
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401, data: { detail: "Session ended" } } }; });
  await api.get("/invoices", { adapter }).catch((error) => error);
  expect(redirect).not.toHaveBeenCalled();
  expect(tokens.getAccess()).toBe("token-a");
});

test("with no refresh token stored, a guardian 401 leaves a session that took over during the seal alone", async () => {
  const { GUARDIAN_MANAGED_MESSAGE } = require("./guardianManaged");
  tokens.clear(); tokens.set({ token: "token-a" });   // a session with no refresh token stored
  const redirect = jest.spyOn(loginReturn, "redirectToLoginAfterExpiry").mockImplementation(() => {});
  let finishSeal;
  const unregister = registerRecoveryLifecycle({ seal: () => new Promise((resolve) => { finishSeal = resolve; }) });
  const adapter = jest.fn(async (config) => { throw { config, response: { status: 401, data: { detail: GUARDIAN_MANAGED_MESSAGE } } }; });
  try {
    const outcome = api.get("/invoices", { adapter }).catch((error) => error);
    for (let i = 0; i < 20 && !finishSeal; i += 1) await Promise.resolve();
    expect(finishSeal).toBeDefined();
    sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
    tokens.set({ token: "token-b", refresh_token: "refresh-b" });   // someone else signed in meanwhile
    finishSeal(true);
    await outcome;
    expect(redirect).not.toHaveBeenCalled();
    expect(tokens.getAccess()).toBe("token-b"); expect(sessionIdentity.get()?.userId).toBe("person-b");
  } finally { unregister(); }
});

test("Google link confirmation cannot use a replacement account token from another tab", async () => {
  const version = sessionIdentity.version();
  localStorage.setItem("equine_token", "another-session");
  const adapter = jest.fn(async config => response(config));
  await expect(api.post("/auth/google/link", {}, {
    adapter, _expectedUser: "person-a", _expectedSessionVersion: version,
  })).rejects.toThrow("session changed");
  expect(adapter).not.toHaveBeenCalled();
});

test("Google password confirmation refusal does not refresh or repeat the request", async () => {
  const refreshing = jest.spyOn(axios, "post").mockRejectedValue(new Error("unexpected refresh"));
  const adapter = jest.fn(async config => { throw { config, response: { status: 401 } }; });
  await expect(api.post("/auth/google/unlink", {}, { adapter })).rejects.toMatchObject({ response: { status: 401 } });
  expect(refreshing).not.toHaveBeenCalled();
  expect(adapter).toHaveBeenCalledTimes(1);
});
test("a request stopped before it goes says it was not sent; an answer set aside after it went does not", async () => {
  activeBarn.set("barn-b");
  const unsent = jest.fn(async (config) => response(config));
  const stopped = await api.post("/safe-fixture", {}, { adapter: unsent, _expectedUser: "person-a", _expectedBarn: "barn-a" }).catch((e) => e);
  expect(unsent).not.toHaveBeenCalled();
  expect(stopped.notSent).toBe(true);
  activeBarn.set("barn-a");
  const sent = jest.fn(async (config) => { activeBarn.set("barn-b"); return response(config); });   // the barn changes while it is on its way
  const discarded = await api.post("/safe-fixture", {}, { adapter: sent, _expectedUser: "person-a", _expectedBarn: "barn-a" }).catch((e) => e);
  expect(sent).toHaveBeenCalledTimes(1);
  expect(discarded.message).toBe("The response belongs to an earlier session or barn.");
  expect(discarded.notSent).toBeUndefined();
});
test("a request queued under an earlier confirmed session is stopped before it goes, and says it was not sent", async () => {
  const adapter = jest.fn(async (config) => response(config));
  const stopped = api.post("/safe-fixture", {}, { adapter, _expectedSessionVersion: -1 });
  await expect(stopped).rejects.toThrow("This request belongs to an earlier confirmed session.");
  await expect(stopped).rejects.toMatchObject({ notSent: true });
  expect(adapter).not.toHaveBeenCalled();
});
