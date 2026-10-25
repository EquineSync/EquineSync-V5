/** @jest-environment node */
import axios from "axios";
import {
  activeBarn, api, sessionIdentity, SESSION_INVALIDATED_EVENT,
  subscribeAuthorityChanges, tokens,
} from "./api";
import { sealRecovery } from "./recoveryLifecycle";
import { redirectToLoginAfterExpiry } from "./loginReturn";

jest.mock("./recoveryLifecycle", () => ({ sealRecovery: jest.fn() }));
jest.mock("./loginReturn", () => ({ redirectToLoginAfterExpiry: jest.fn() }));

const originalEvent = global.Event;
let cleanups;
const subscribe = listener => {
  const remove = subscribeAuthorityChanges(listener);
  cleanups.push(remove);
  return remove;
};
const snapshot = () => ({
  identity: sessionIdentity.get(), version: sessionIdentity.version(),
  credentialsCurrent: sessionIdentity.credentialsCurrent(), barn: activeBarn.get(),
});
const response = config => ({ data: {}, status: 200, statusText: "OK", headers: {}, config });
const person = { id: "synthetic-a", barn_id: "synthetic-home" };

beforeEach(() => {
  cleanups = [];
  const items = new Map();
  global.localStorage = {
    getItem: jest.fn(key => items.has(key) ? items.get(key) : null),
    setItem: jest.fn((key, value) => items.set(key, String(value))),
    removeItem: jest.fn(key => items.delete(key)),
  };
  delete global.window;
  global.Event = class { constructor(type) { this.type = type; } };
  tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "synthetic-access", refresh_token: "synthetic-refresh" });
  sessionIdentity.set(person);
  jest.clearAllMocks();
});
afterEach(() => {
  cleanups.forEach(remove => remove());
  jest.restoreAllMocks();
  delete global.localStorage;
  delete global.window;
  global.Event = originalEvent;
});

test.each([
  ["logout/null", null, null],
  ["different actor", { id: "synthetic-b", barn_id: "synthetic-home" }, { userId: "synthetic-b", barnId: "synthetic-home" }],
  ["same actor reconfirmed", person, { userId: person.id, barnId: person.barn_id }],
  ["primary barn fallback", { id: "synthetic-b", primary_barn_id: "synthetic-fallback" }, { userId: "synthetic-b", barnId: "synthetic-fallback" }],
])("set %s publishes the completed identity/version before returning", (_, user, identity) => {
  const before = sessionIdentity.version(), observed = [];
  let returned = false;
  subscribe((...args) => observed.push({ ...snapshot(), args, returned }));
  sessionIdentity.set(user);
  returned = true;
  expect(observed).toEqual([{
    identity, version: before + 1, credentialsCurrent: Boolean(user), barn: null,
    args: [], returned: false,
  }]);
  if (user) expect(user).not.toHaveProperty("userId");
});

test("beginValidation signals the barrier synchronously and preserves its ticket and request refusal", async () => {
  activeBarn.set("synthetic-selected");
  const observed = [], old = { version: sessionIdentity.version(), barnId: activeBarn.get() };
  subscribe(() => observed.push(snapshot()));
  const ticket = sessionIdentity.beginValidation();
  expect(observed).toEqual([{ identity: null, version: old.version + 1, credentialsCurrent: true, barn: "synthetic-selected" }]);
  expect(ticket).toEqual({ version: old.version + 1, barnId: "synthetic-selected" });
  expect(sessionIdentity.validationCurrent(ticket)).toBe(true);
  expect(sessionIdentity.validationCurrent(old)).toBe(false);
  const adapter = jest.fn(async config => response(config));
  await expect(api.get("/synthetic-private", { adapter })).rejects.toThrow(/confirm/i);
  expect(adapter).not.toHaveBeenCalled();
});

test("a reentrant observer cannot rebind beginValidation's returned ticket to a newer authority", () => {
  activeBarn.set("synthetic-old");
  const before = sessionIdentity.version();
  let remove;
  remove = subscribe(() => {
    remove();
    activeBarn.set("synthetic-new");
    sessionIdentity.set({ id: "synthetic-b", barn_id: "synthetic-new" });
  });
  const ticket = sessionIdentity.beginValidation();
  expect(ticket).toEqual({ version: before + 1, barnId: "synthetic-old" });
  expect(sessionIdentity.version()).toBe(before + 2);
  expect(sessionIdentity.validationCurrent(ticket)).toBe(false);
});

test.each([false, true])("invalidate(%s) keeps authority observation separate from the existing invalidation event", notify => {
  const order = [], observed = [], before = sessionIdentity.version();
  global.window = { dispatchEvent: jest.fn(event => order.push(event.type)) };
  subscribe(() => {
    order.push("authority");
    observed.push({ identity: sessionIdentity.get(), version: sessionIdentity.version() });
  });
  sessionIdentity.invalidate(notify);
  expect(observed).toEqual([{ identity: null, version: before + 1 }]);
  expect(sessionIdentity.version()).toBe(before + 1);
  expect(order).toEqual(notify ? ["authority", SESSION_INVALIDATED_EVENT] : ["authority"]);
  expect(window.dispatchEvent).toHaveBeenCalledTimes(notify ? 1 : 0);
});

test.each([
  ["set", () => activeBarn.set("synthetic-new"), "synthetic-new"],
  ["clear", () => activeBarn.clear(), null],
  ["set null", () => activeBarn.set(null), null],
])("selected-barn %s is visible synchronously without changing identity/version", (_, mutate, barn) => {
  activeBarn.set("synthetic-old");
  const before = snapshot(), observed = [];
  subscribe(() => observed.push(snapshot()));
  mutate();
  expect(observed).toEqual([{ ...before, barn }]);
});

test("ordinary token rotation signals with no payload and preserves a current request and validation ticket", async () => {
  const before = snapshot(), ticket = { version: before.version, barnId: before.barn };
  let finish;
  const adapter = jest.fn(config => new Promise(resolve => { finish = () => resolve(response(config)); }));
  const pending = api.get("/synthetic-private", { adapter });
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  expect(finish).toEqual(expect.any(Function));
  const listener = jest.fn(); subscribe(listener);
  tokens.set({ token: "synthetic-rotated", refresh_token: "synthetic-rotated-refresh" });
  expect(listener.mock.calls).toEqual([[]]);
  expect(snapshot()).toEqual(before);
  expect(sessionIdentity.validationCurrent(ticket)).toBe(true);
  finish();
  expect((await pending).status).toBe(200);
  expect(adapter).toHaveBeenCalledTimes(1);
});

test.each(["identity-first", "tokens-first"])("sign-in %s order stays observable without extra identity transitions", order => {
  const before = sessionIdentity.version(), observed = [];
  subscribe(() => observed.push({ identity: sessionIdentity.get()?.userId, version: sessionIdentity.version(), access: tokens.getAccess() }));
  const setIdentity = () => sessionIdentity.set({ id: "synthetic-b", barn_id: "synthetic-home" });
  const setTokens = () => tokens.set({ token: "synthetic-b-access", refresh_token: "synthetic-b-refresh" });
  if (order === "identity-first") { setIdentity(); setTokens(); }
  else { setTokens(); setIdentity(); }
  expect(observed).toEqual(order === "identity-first" ? [
    { identity: "synthetic-b", version: before + 1, access: "synthetic-access" },
    { identity: "synthetic-b", version: before + 1, access: "synthetic-b-access" },
  ] : [
    { identity: "synthetic-a", version: before, access: "synthetic-b-access" },
    { identity: "synthetic-b", version: before + 1, access: "synthetic-b-access" },
  ]);
  expect(sessionIdentity.credentialsCurrent()).toBe(true);
});

test("tokens.clear notifies after removal without manufacturing an identity/version transition", () => {
  const before = snapshot(), observed = [];
  subscribe(() => observed.push({ state: snapshot(), access: tokens.getAccess(), refresh: tokens.getRefresh() }));
  tokens.clear();
  expect(observed).toEqual([{ state: before, access: null, refresh: null }]);
});

test("all direct observation signals leave invalidation, requests, recovery and navigation untouched", () => {
  global.window = { dispatchEvent: jest.fn() };
  const get = jest.spyOn(api, "get"), post = jest.spyOn(api, "post"), refresh = jest.spyOn(axios, "post");
  const listener = jest.fn(); subscribe(listener);
  sessionIdentity.set(null); sessionIdentity.set(person); sessionIdentity.beginValidation();
  sessionIdentity.invalidate(false); activeBarn.set("synthetic-selected"); activeBarn.clear();
  tokens.set({ token: "synthetic-next" }); tokens.clear();
  expect(listener).toHaveBeenCalledTimes(8);
  expect(listener.mock.calls.every(args => args.length === 0)).toBe(true);
  expect(window.dispatchEvent).not.toHaveBeenCalled();
  expect(get).not.toHaveBeenCalled(); expect(post).not.toHaveBeenCalled(); expect(refresh).not.toHaveBeenCalled();
  expect(sealRecovery).not.toHaveBeenCalled(); expect(redirectToLoginAfterExpiry).not.toHaveBeenCalled();
});

test("same callback subscriptions own separate idempotent cleanup and need no browser", () => {
  const listener = jest.fn(), first = subscribe(listener), second = subscribe(listener);
  expect(listener).not.toHaveBeenCalled();
  sessionIdentity.invalidate();
  expect(listener).toHaveBeenCalledTimes(2);
  first(); first();
  activeBarn.clear();
  expect(listener).toHaveBeenCalledTimes(3);
  second(); tokens.clear();
  expect(listener).toHaveBeenCalledTimes(3);
  expect(typeof window).toBe("undefined");
});

test("cleanup during delivery skips removed listeners and new subscriptions await the next signal", () => {
  const late = jest.fn(), removed = jest.fn();
  let removeSecond, added = false;
  subscribe(() => { removeSecond(); if (!added) { added = true; subscribe(late); } });
  removeSecond = subscribe(removed);
  activeBarn.clear();
  expect(removed).not.toHaveBeenCalled(); expect(late).not.toHaveBeenCalled();
  activeBarn.clear();
  expect(late).toHaveBeenCalledTimes(1);
});

test("a throwing observer cannot stop a later observer, identity barrier or legacy event", () => {
  global.window = { dispatchEvent: jest.fn() };
  subscribe(() => { throw new Error("synthetic observer failure"); });
  const listener = jest.fn(); subscribe(listener);
  expect(() => sessionIdentity.invalidate()).not.toThrow();
  expect(sessionIdentity.get()).toBeNull();
  expect(listener).toHaveBeenCalledTimes(1);
  expect(window.dispatchEvent.mock.calls[0][0].type).toBe(SESSION_INVALIDATED_EVENT);
  expect(() => tokens.clear()).not.toThrow();
  expect(tokens.getAccess()).toBeNull();
});

test.each(["set", "clear"])("tokens.%s notifies partial storage failure without swallowing or replacing the error", method => {
  const failure = new Error("synthetic storage failure"), listener = jest.fn();
  subscribe(() => { throw new Error("synthetic observer failure"); }); subscribe(listener);
  if (method === "set") {
    const store = localStorage.setItem.getMockImplementation();
    localStorage.setItem.mockImplementationOnce(store).mockImplementationOnce(() => { throw failure; });
    expect(() => tokens.set({ token: "synthetic-next", refresh_token: "synthetic-next-refresh" })).toThrow(failure);
    expect(tokens.getAccess()).toBe("synthetic-next");
  } else {
    localStorage.removeItem.mockImplementationOnce(() => { throw failure; });
    expect(() => tokens.clear()).toThrow(failure);
    expect(sessionIdentity.credentialsCurrent()).toBe(false);
  }
  expect(listener.mock.calls).toEqual([[]]);
});

test.each(["set", "beginValidation"])("identity %s storage failure still signals its changed identity/version", method => {
  const before = sessionIdentity.version(), failure = new Error("synthetic read failure"), observed = [];
  subscribe(() => observed.push({ identity: sessionIdentity.get(), version: sessionIdentity.version() }));
  localStorage.getItem.mockImplementation(() => { throw failure; });
  expect(() => method === "set" ? sessionIdentity.set(null) : sessionIdentity.beginValidation()).toThrow(failure);
  expect(observed).toEqual([{ identity: null, version: before + 1 }]);
});

test.each(["set", "clear"])("barn %s preserves storage-failure handling and signals the actual unchanged preference", method => {
  activeBarn.set("synthetic-old");
  const observed = []; subscribe(() => observed.push(activeBarn.get()));
  localStorage.setItem.mockImplementation(() => { throw new Error("synthetic failure"); });
  localStorage.removeItem.mockImplementation(() => { throw new Error("synthetic failure"); });
  expect(() => method === "set" ? activeBarn.set("synthetic-new") : activeBarn.clear()).not.toThrow();
  expect(observed).toEqual(["synthetic-old"]);
});

test("invalid subscriber is rejected at registration without changing authority", () => {
  const before = snapshot();
  expect(() => subscribeAuthorityChanges(null)).toThrow(TypeError);
  expect(snapshot()).toEqual(before);
});
