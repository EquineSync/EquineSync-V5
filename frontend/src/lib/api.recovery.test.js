import axios from "axios";
import { api, activeBarn, sessionIdentity, tokens } from "./api";
const response = (config) => ({ data: {}, status: 200, statusText: "OK", headers: {}, config });
beforeEach(() => { localStorage.clear(); sessionIdentity.set({ id: "person-a", barn_id: "barn-a" }); tokens.set({ token: "token-a", refresh_token: "refresh-a" }); });
afterEach(() => jest.restoreAllMocks());
test("same-barn account change rejects a queued request before its adapter runs", async () => {
  const adapter = jest.fn(async (config) => response(config)); sessionIdentity.set({ id: "person-b", barn_id: "barn-a" });
  await expect(api.post("/safe-fixture", {}, { adapter, _expectedUser: "person-a", _expectedBarn: "barn-a" })).rejects.toThrow("another session");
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
  await expect(api.post("/invoices", {}, { adapter })).rejects.toThrow("another tab");
  expect(adapter).not.toHaveBeenCalled(); expect(sessionIdentity.get()).toBeNull();
});

test("a response from a prior person is not delivered to the new session", async () => {
  let finish; const adapter = jest.fn((config) => new Promise((resolve) => { finish = () => resolve(response(config)); }));
  const outcome = api.get("/private-fixture", { adapter }).catch((error) => error);
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  sessionIdentity.set({ id: "person-b", barn_id: "barn-a" }); tokens.set({ token: "token-b" }); finish();
  expect((await outcome).message).toContain("earlier session");
});
