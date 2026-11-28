// FF-01-R004: the kept search query, on its own. It is handed back once, only on a return to its history entry,
// and only while the same person, home barn and active barn hold; it watches authority itself while held (A2),
// so changes made while the app shell is down (the re-confirmation after a Back) are not missed.
import { activeBarn, sessionIdentity, subscribeAuthorityChanges, tokens } from "./api";
import { forgetSearchForReturn, keepSearchForReturn, noteSearchLocation, recheckSearchForReturn, takeSearchForReturn } from "./searchReturn";

let subscriptions;
jest.mock("./api", () => {
  const real = jest.requireActual("./api");
  return { ...real, subscribeAuthorityChanges: jest.fn() };
});

const morgan = { id: "morgan", barn_id: "barn-cedar" };
const keep = () => keepSearchForReturn({ entryKey: "entry-a", query: "Valencia", user: morgan });
const leaveAndReturn = (user = morgan) => { noteSearchLocation("entry-b"); return takeSearchForReturn({ entryKey: "entry-a", user }); };

beforeEach(() => {
  subscriptions = [];
  subscribeAuthorityChanges.mockImplementation((listener) => {
    const unsubscribe = jest.fn(jest.requireActual("./api").subscribeAuthorityChanges(listener));
    subscriptions.push(unsubscribe);
    return unsubscribe;
  });
  localStorage.clear();
  tokens.set({ token: "access-morgan", refresh_token: "refresh-morgan" });
  activeBarn.set("barn-cedar");
  sessionIdentity.set(morgan);
});
afterEach(() => { forgetSearchForReturn(); tokens.clear(); sessionIdentity.set(null); localStorage.clear(); });

test("handed back on a return to its own entry, for the same person and barn", () => {
  keep();
  expect(leaveAndReturn()).toBe("Valencia");
});

test("not handed back while the page was never left (a blocked navigation)", () => {
  keep();
  expect(takeSearchForReturn({ entryKey: "entry-a", user: morgan })).toBeNull();
});

test("not handed back on another entry, and that does not use it up", () => {
  keep();
  noteSearchLocation("entry-b");
  expect(takeSearchForReturn({ entryKey: "entry-c", user: morgan })).toBeNull();
  expect(takeSearchForReturn({ entryKey: "entry-a", user: morgan })).toBe("Valencia");
});

test("handed back once only", () => {
  keep();
  expect(leaveAndReturn()).toBe("Valencia");
  expect(leaveAndReturn()).toBeNull();
});

test.each([
  ["a cleared session", () => tokens.clear()],
  ["another active barn", () => activeBarn.set("barn-oak")],
  ["another active barn and back again", () => { activeBarn.set("barn-oak"); activeBarn.set("barn-cedar"); }],
  ["another confirmed person", () => sessionIdentity.set({ id: "riley", barn_id: "barn-cedar" })],
  ["the same person confirmed in another home barn", () => sessionIdentity.set({ id: "morgan", barn_id: "barn-elm" })],
  ["sign-out and sign-in again as the same person", () => { tokens.clear(); tokens.set({ token: "access-2", refresh_token: "refresh-2" }); sessionIdentity.set(morgan); }],
])("%s, with no app shell listening, drops the kept query", (_name, change) => {
  keep();
  change();
  expect(leaveAndReturn()).toBeNull();
});

test("a re-confirmation of the same session (identity briefly unconfirmed) keeps it", () => {
  keep();
  sessionIdentity.beginValidation();
  sessionIdentity.set(morgan);
  expect(leaveAndReturn()).toBe("Valencia");
});

test.each([
  ["another person", { id: "riley", barn_id: "barn-cedar" }],
  ["another home barn", { id: "morgan", barn_id: "barn-elm" }],
])("the return itself refuses %s, even if no signal said so", (_name, user) => {
  keep();
  expect(leaveAndReturn(user)).toBeNull();
});

test("the return refuses an active barn that changed with no signal at all", () => {
  keep();
  localStorage.setItem("equine_active_barn", "barn-oak");
  expect(leaveAndReturn()).toBeNull();
});

test("the return refuses an unconfirmed session", () => {
  keep();
  sessionIdentity.beginValidation();
  expect(leaveAndReturn()).toBeNull();
});

// #1727: a Back re-confirms the session, and a browser shows the shell the returned entry before that starts.
// After a Back the query waits for a session confirmed since that Back; until then it is neither handed back
// nor used up, and every guard above still holds.
const back = () => window.dispatchEvent(new PopStateEvent("popstate"));
const leave = () => noteSearchLocation("entry-b");
const atKeptEntry = (user = morgan) => takeSearchForReturn({ entryKey: "entry-a", user });
const reconfirm = (user = morgan) => { sessionIdentity.beginValidation(); sessionIdentity.set(user); };

test("after a Back, the session from before the Back is not handed the query, and the confirmed one is", () => {
  keep(); leave(); back();
  expect(atKeptEntry()).toBeNull();
  reconfirm();
  expect(atKeptEntry()).toBe("Valencia");
  expect(atKeptEntry()).toBeNull();
});

test("after a Back, a session still being confirmed is not handed the query and does not use it up", () => {
  keep(); leave(); back();
  sessionIdentity.beginValidation();
  expect(atKeptEntry()).toBeNull();
  sessionIdentity.set(morgan);
  expect(atKeptEntry()).toBe("Valencia");
});

test("each Back waits for its own confirmation", () => {
  keep(); leave(); back(); reconfirm();
  back();
  expect(atKeptEntry()).toBeNull();
  reconfirm();
  expect(atKeptEntry()).toBe("Valencia");
});

test.each([
  ["a cleared session", () => tokens.clear()],
  ["another active barn", () => activeBarn.set("barn-oak")],
  ["another active barn and back again", () => { activeBarn.set("barn-oak"); activeBarn.set("barn-cedar"); }],
  ["another confirmed person", () => sessionIdentity.set({ id: "riley", barn_id: "barn-cedar" })],
  ["the same person confirmed in another home barn", () => sessionIdentity.set({ id: "morgan", barn_id: "barn-elm" })],
  ["sign-out and sign-in again as the same person", () => { tokens.clear(); tokens.set({ token: "access-2", refresh_token: "refresh-2" }); sessionIdentity.set(morgan); }],
])("%s while the query waits after a Back drops it", (_name, change) => {
  keep(); leave(); back();
  expect(atKeptEntry()).toBeNull();
  change();
  reconfirm();
  expect(atKeptEntry()).toBeNull();
});

test.each([
  ["another person", { id: "riley", barn_id: "barn-cedar" }],
  ["another home barn", { id: "morgan", barn_id: "barn-elm" }],
])("after a Back and its confirmation the return itself still refuses %s", (_name, user) => {
  keep(); leave(); back(); reconfirm();
  expect(atKeptEntry(user)).toBeNull();
  expect(atKeptEntry()).toBeNull();
});

test("after a Back and its confirmation the return still refuses an active barn that changed with no signal", () => {
  keep(); leave(); back(); reconfirm();
  localStorage.setItem("equine_active_barn", "barn-oak");
  expect(atKeptEntry()).toBeNull();
});

test("after a Back and its confirmation another entry gets nothing, and that does not use it up", () => {
  keep(); leave(); back(); reconfirm();
  expect(takeSearchForReturn({ entryKey: "entry-c", user: morgan })).toBeNull();
  expect(atKeptEntry()).toBe("Valencia");
});

test("after a Back and its confirmation a page that was never left gets nothing", () => {
  keep(); back(); reconfirm();
  expect(atKeptEntry()).toBeNull();
});

test("a Back whose session cannot be read drops the query", () => {
  keep(); leave();
  const version = jest.spyOn(sessionIdentity, "version").mockImplementation(() => { throw new Error("unreadable"); });
  try { back(); } finally { version.mockRestore(); }
  reconfirm();
  expect(atKeptEntry()).toBeNull();
});

test("after a Back, a return whose session cannot be read gets nothing and uses the query up", () => {
  keep(); leave(); back(); reconfirm();
  const get = jest.spyOn(sessionIdentity, "get").mockImplementation(() => { throw new Error("unreadable"); });
  try { expect(atKeptEntry()).toBeNull(); } finally { get.mockRestore(); }
  expect(atKeptEntry()).toBeNull();
});

test("with no Back, a return under an unconfirmed session uses the query up, as before", () => {
  keep();
  sessionIdentity.beginValidation();
  expect(leaveAndReturn()).toBeNull();
  sessionIdentity.set(morgan);
  expect(atKeptEntry()).toBeNull();
});

test("a page leaving takes it", () => {
  keep();
  window.dispatchEvent(new Event("pagehide"));
  expect(leaveAndReturn()).toBeNull();
});

test("nothing is kept without a person, an entry, a query or a session", () => {
  for (const args of [{ user: null }, { entryKey: null }, { query: "" }]) {
    keepSearchForReturn({ entryKey: "entry-a", query: "Valencia", user: morgan, ...args });
    expect(leaveAndReturn()).toBeNull();
  }
  tokens.clear();
  keep();
  expect(leaveAndReturn()).toBeNull();
  expect(subscriptions).toHaveLength(0);
});

test("it watches authority only while it holds a query, with one subscription at a time", () => {
  keep();
  keep();
  expect(subscriptions).toHaveLength(2);
  expect(subscriptions[0]).toHaveBeenCalledTimes(1);
  expect(subscriptions[1]).not.toHaveBeenCalled();
  expect(leaveAndReturn()).toBe("Valencia");
  expect(subscriptions[1]).toHaveBeenCalledTimes(1);
  keep(); recheckSearchForReturn(); forgetSearchForReturn();
  expect(subscriptions[2]).toHaveBeenCalledTimes(1);
  keep(); tokens.clear();
  expect(subscriptions[3]).toHaveBeenCalledTimes(1);
});
