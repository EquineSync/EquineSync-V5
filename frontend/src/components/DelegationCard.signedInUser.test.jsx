// Limit 13 of #1778, with the real AuthProvider: once the delegate's accept is saved, a screen gated on the signed-in
// user's delegated capability (lib/permissions.js can()) shows it without a new sign-in or a reload, because the card
// has /auth/me read again. A decline reads nothing, and a reply for an account that has since changed is not applied.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import { can } from "../lib/permissions";
import { toast } from "sonner";
import DelegationCard from "./DelegationCard";

jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
// Someone who cannot delegate: the editor is off, and an answer is a plain request (as in DelegationCard.test.jsx).
// Its read is one function, as the hook's is: the card reads the list again whenever it changes. For a delegator
// (mockEditor.on), a grant is one request through the client, as the editor's command is.
const mockRead = (...args) => require("../lib/api").api.get(...args);
const mockEditor = { on: false };
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: (options) => ({
  disabled: !mockEditor.on, locked: false, pending: null, busy: false, recovery: { status: "ready" },
  read: mockRead, refreshSource: jest.fn(), capture: () => () => true,
  sourceReview: null, reviewSource: async () => false, acceptReviewedSource: () => {}, requestConfig: {},
  guardLeave: (action) => action(),
  execute: async (action, data) => {
    if (!mockEditor.on) return null;
    const result = await require("../lib/api").api.post("/delegations", data);
    await options.onSuccess?.(result.data, action);
    return result;
  },
}) }));

const CAP = "incident:resolve";
const groom = (held) => ({ id: "g", full_name: "Gus Groom", role: "groom", barn_id: "barn-a", delegated_capabilities: held });
const other = { id: "o", full_name: "Olive Owner", role: "horse_owner", barn_id: "barn-a", delegated_capabilities: [] };
const offer = (extra = {}) => ({ id: "d2", from_name: "Ada", to_name: "Gus", capabilities: [CAP], starts_at: "2026-12-01", ends_at: "2026-12-09",
  reason: "Show weekend", status: "pending", live: false, lapsed: false, can_respond: true, can_withdraw: false, ...extra });
const defer = () => { let resolve; const promise = new Promise((yes) => { resolve = yes; }); return { promise, resolve }; };

function Gate() {  // a screen gated on the capability, as the incident and care screens are
  const { user, loading } = useAuth();
  return <output data-testid="gate">{loading ? "confirming account" : user ? (can(user, CAP) ? "may resolve incidents" : "may not resolve incidents") : "signed out"}</output>;
}
const mount = () => render(<AuthProvider><Gate /><DelegationCard /></AuthProvider>);
const meReads = () => api.get.mock.calls.filter(([url]) => url === "/auth/me").length;

let me, saved;
beforeEach(() => {
  mockEditor.on = false;
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-g", refresh_token: "refresh-g" });
  saved = false; me = () => groom(saved ? [CAP] : []);
  jest.spyOn(api, "get").mockImplementation(async (url) => {
    if (url === "/auth/me") return { data: me() };
    if (url === "/delegations") return { data: { acceptance_required: true, can_delegate: false, active_for_me: saved ? [CAP] : [], delegable_capabilities: [],
      delegations: [saved ? offer({ status: "active", live: true, can_respond: false }) : offer()] } };
    return { data: [] };
  });
  jest.spyOn(api, "post").mockImplementation(async () => { saved = true; return { data: { id: "d2", status: "active" } }; });
});
afterEach(() => { jest.restoreAllMocks(); });

test("once the delegate accepts, a screen gated on the capability shows it, from one more read of the signed-in user", async () => {
  mount();
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
  expect(meReads()).toBe(2);
  expect(api.post).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live"));
});

test("a decline reads the signed-in user no more, and the screen stays as it was", async () => {
  api.post.mockImplementation(async () => ({ data: { id: "d2", status: "declined" } }));
  mount();
  fireEvent.click(await screen.findByTestId("delegation-decline-d2"));
  fireEvent.click(screen.getByTestId("delegation-decline-confirm-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(meReads()).toBe(1);
  expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
});

test("an accept answered 409, because it was already accepted on another tab, still shows the capability on the gated screen", async () => {
  saved = true;  // accepted elsewhere; this tab's list is older and still offers Accept
  let first = true;
  const read = api.get.getMockImplementation();
  api.get.mockImplementation(async (url) => {
    if (url === "/delegations" && first) { first = false; return { data: { acceptance_required: true, can_delegate: false, active_for_me: [], delegable_capabilities: [], delegations: [offer()] } }; }
    return read(url);
  });
  me = () => groom([]);  // this tab's session was read before the accept elsewhere
  api.post.mockImplementation(async () => { throw { response: { status: 409, data: { detail: "This delegation is not awaiting an answer" } } }; });
  mount();
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
  me = () => groom([CAP]);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
  expect(meReads()).toBe(2);
  await waitFor(() => expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live"));
});

// This one passes without the card's re-read too: it pins that the re-read the card asks for relies on AuthContext's
// own check (refreshMe keeps nothing read for an account other than the one signed in), not on anything in the card.
// api.post is spied here, so the client's own check, which refuses a response for an earlier session, is not run.
test("an accept whose answer lands after another account signed in puts nothing of the former account on the new one", async () => {
  const answer = defer();
  api.post.mockImplementation(() => answer.promise);
  let session;
  function Session() { session = useAuth(); return null; }
  render(<AuthProvider><Session /><Gate /><DelegationCard /></AuthProvider>);
  fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  act(() => { tokens.set({ token: "access-o", refresh_token: "refresh-o" }); session.setSession(other); });
  expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
  saved = true;  // the former account's accept is saved, and a late read of /auth/me still answers for it
  await act(async () => { answer.resolve({ data: { id: "d2", status: "active" } }); });
  await act(async () => {});
  expect(session.user.id).toBe("o");
  expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
});

// Through the real API client: an adapter answers, so the client's own checks on every request and response run. Reading
// the signed-in user again moves the session's identity version, and the client refuses the response to any request
// sent before that (lib/api.js), so the card's reads after an answer must not overlap that read.
describe("through the real API client", () => {
  const CAP2 = "care:acknowledge_miss";
  const offers = () => [
    offer({ id: "d2", ...(server.held.has(CAP) ? { status: "active", live: true, can_respond: false } : {}) }),
    offer({ id: "d3", to_name: "Gus", capabilities: [CAP2], ...(server.held.has(CAP2) ? { status: "active", live: true, can_respond: false } : {}) }),
  ];
  const capOf = { d2: CAP, d3: CAP2 };
  let server, adapter;
  const reply = (config, data) => ({ data, status: 200, statusText: "OK", headers: {}, config });
  const failure = (config, status, data) => Object.assign(new Error(status ? `Request failed with status code ${status}` : "Network Error"),
    { config, isAxiosError: true, ...(status ? { response: { status, data, headers: {}, config } } : {}) });
  const later = (ms) => new Promise((done) => setTimeout(done, ms));
  beforeEach(() => {
    jest.restoreAllMocks();  // no spies here: every request goes through the client to the adapter
    adapter = api.defaults.adapter;
    server = { held: new Set(), posts: [], answered: false, listDelay: 0, holdMe: false, holdNext: 0, meQueue: [], meReads: 0, listReads: 0, answer: "saved",
      canDelegate: false, grants: 0, holdAnswers: false, answerQueue: [] };
    api.defaults.adapter = async (config) => {
      const url = config.url;
      if (url === "/auth/me") {
        server.meReads += 1;
        // What the server holds when the read arrives, for the account and barn the read was sent with: the other
        // account holds nothing delegated, nor does the groom in barn B (a delegation is the barn's).
        const header = (name) => config.headers?.get?.(name) ?? config.headers?.[name];
        const snapshot = header("Authorization") === "Bearer access-o" ? other
          : header("X-Active-Barn") === "barn-b" ? groom([]) : groom([...server.held]);
        if (server.holdNext > 0) { server.holdNext -= 1; await new Promise((release) => server.meQueue.push(release)); }
        else if (server.holdMe && server.answered) await new Promise((release) => server.meQueue.push(release));
        return reply(config, snapshot);
      }
      if (url === "/delegations" && config.method === "post") { server.grants += 1; return reply(config, { id: "d9", status: "pending" }); }
      if (url === "/staff-portal/staff-directory") return reply(config, [{ id: "g1", full_name: "Gus Groom", role: "groom" }]);
      if (url === "/delegations") {
        server.listReads += 1;
        const list = { acceptance_required: true, can_delegate: server.canDelegate, active_for_me: [...server.held],
          delegable_capabilities: server.canDelegate ? [CAP2] : [], delegations: offers() };
        if (server.answered && server.listDelay) await later(server.listDelay);  // the list answers after the user read does
        return reply(config, list);
      }
      const answer = /^\/delegations\/(d\d)\/respond$/.exec(url);
      if (answer && config.method === "post") {
        server.posts.push(answer[1]); server.answered = true; server.held.add(capOf[answer[1]]);  // saved, or saved elsewhere
        if (server.holdAnswers) await new Promise((release) => server.answerQueue.push(release));  // saved; its response held
        if (server.answer === "409") throw failure(config, 409, { detail: "This delegation is not awaiting an answer" });
        if (server.answer === "503") throw failure(config, 503, { detail: "Service unavailable" });
        return reply(config, { id: answer[1], status: "active" });
      }
      return reply(config, []);
    };
  });
  afterEach(() => { api.defaults.adapter = adapter; });

  function Gate2() { const { user } = useAuth(); return <output data-testid="gate2">{user && can(user, CAP2) ? "may acknowledge a missed check" : "may not acknowledge a missed check"}</output>; }
  function CardWhenSignedIn() { const { user, loading } = useAuth(); return !loading && user ? <DelegationCard /> : null; }  // as behind the app's routes
  const mountSignedIn = () => render(<AuthProvider><Gate /><Gate2 /><CardWhenSignedIn /></AuthProvider>);

  test.each([["is saved", "saved"], ["is answered 409, as when it was already accepted on another tab", "409"], ["is answered 503, though it was saved", "503"]])(
    "an accept that %s: the list read after it is not refused for the signed-in user's read, so the card shows the answer", async (_, answer) => {
      server.answer = answer; server.listDelay = 30;
      mountSignedIn();
      fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
      await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
      await waitFor(() => expect(screen.getByTestId("delegation-d2")).toHaveTextContent("live"));
      await act(async () => { await later(60); });
      expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
      expect(server.posts).toEqual(["d2"]);
    });

  test("two accepts in a row: the gated screens show both capabilities, and each answer is sent once", async () => {
    server.holdMe = true;
    mountSignedIn();
    const releaseAll = async () => { while (server.meQueue.length) { const release = server.meQueue.shift(); await act(async () => { release(); await later(5); }); } };
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(server.meQueue.length).toBe(1));
    fireEvent.click(screen.getByTestId("delegation-accept-d3"));  // as soon as the first answer is back
    await act(async () => { await later(5); });
    expect(server.posts).toEqual(["d2"]);  // that click sent nothing: no answer is sent while the first's read is out
    await releaseAll();
    const second = await screen.findByTestId("delegation-accept-d3");
    await waitFor(() => expect(second).not.toBeDisabled());
    fireEvent.click(second);
    await waitFor(() => expect(server.meQueue.length).toBe(1));
    await releaseAll();
    await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
    await waitFor(() => expect(screen.getByTestId("gate2")).toHaveTextContent("may acknowledge a missed check"));
    expect(server.posts).toEqual(["d2", "d3"]);
  });

  // The lead's B04 on #1870 (known limit 3), as Identity's disposable test found it on 535aec24: the first accept's read
  // of the signed-in user is held past five seconds, the second offer is accepted once its control is back on, and the
  // two reads are released in the order they were started. refreshMe kept the first and dropped the second (it keeps
  // nothing read under an identity version since moved), so the second gate still refused.
  const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); });
  const acceptBothPastTheWait = async () => {
    await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
    server.holdNext = 2;  // the two accepts' reads of the signed-in user; any later read answers at once
    fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
    await waitFor(() => expect(server.meQueue.length).toBe(1));
    await act(async () => { jest.advanceTimersByTime(5000); });
    const second = await screen.findByTestId("delegation-accept-d3");
    await waitFor(() => expect(second).not.toBeDisabled());
    fireEvent.click(second);
    await waitFor(() => expect(server.meQueue.length).toBe(2));
  };
  const releaseInOrder = async () => { for (const release of server.meQueue.splice(0)) { await act(async () => { release(); }); await settle(); } };

  test("two accepts, the first read of the signed-in user held past five seconds and the two released in the order they were started: both gated screens show their capability, and each answer is sent once", async () => {
    jest.useFakeTimers();
    try {
      mountSignedIn();
      await acceptBothPastTheWait();
      const lists = server.listReads;
      server.holdNext = 1;  // the read once more, alone
      await releaseInOrder();
      await waitFor(() => expect(server.meQueue).toHaveLength(1));
      expect(server.listReads).toBe(lists);  // the second accept's list read waits for the read once more too
      await releaseInOrder();
      await waitFor(() => expect(server.listReads).toBe(lists + 1));
      await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
      await waitFor(() => expect(screen.getByTestId("gate2")).toHaveTextContent("may acknowledge a missed check"));
      await waitFor(() => expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live"));
      await settle();
      expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
      expect(server.posts).toEqual(["d2", "d3"]);
      expect(server.meQueue).toHaveLength(0);  // every read settled
      expect(server.meReads).toBe(4);  // the session's own, one for each accept, and one more, alone
    } finally { jest.useRealTimers(); }
  });

  // The review of 99979bae: the second read lands first and is applied. The first, landing later, is dropped, as read
  // under an identity version since moved, so the list is read at once and nothing is read again.
  test("two accepts, the first read of the signed-in user held past five seconds and the second's landing first: it is applied, the list is read at once, and the first, landing later, is followed by no read more", async () => {
    jest.useFakeTimers();
    try {
      mountSignedIn();
      await acceptBothPastTheWait();
      const lists = server.listReads;
      const [first, second] = server.meQueue.splice(0);
      await act(async () => { second(); });
      await settle();
      await waitFor(() => expect(screen.getByTestId("gate2")).toHaveTextContent("may acknowledge a missed check"));
      await waitFor(() => expect(server.listReads).toBe(lists + 1));  // not after the first lands, nor five seconds on
      await waitFor(() => expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live"));
      await act(async () => { first(); });
      await settle();
      expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents");
      expect(screen.getByTestId("gate2")).toHaveTextContent("may acknowledge a missed check");
      expect(screen.queryByTestId("delegation-unconfirmed")).not.toBeInTheDocument();
      expect(server.meReads).toBe(3);  // the session's own and the two accepts': none more
      expect(server.listReads).toBe(lists + 1);
      expect(server.posts).toEqual(["d2", "d3"]);
    } finally { jest.useRealTimers(); }
  });

  // Stale responses: the two reads still out are for the account and barn they were sent with. Neither reaches a session
  // that has changed since, and the card asks for no read more for it.
  test("two overlapping reads of the signed-in user that land after another account signed in on this tab put nothing of the former account on it, and no read more is made", async () => {
    jest.useFakeTimers();
    try {
      let session;
      function Session() { session = useAuth(); return null; }
      render(<AuthProvider><Session /><Gate /><Gate2 /><CardWhenSignedIn /></AuthProvider>);
      await acceptBothPastTheWait();
      act(() => { tokens.set({ token: "access-o", refresh_token: "refresh-o" }); session.setSession(other); });
      await releaseInOrder();
      await settle();
      expect(session.user.id).toBe("o");
      expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
      expect(screen.getByTestId("gate2")).toHaveTextContent("may not acknowledge a missed check");
      expect(server.meReads).toBe(3);  // the session's own and the two accepts': none for the account now signed in
      expect(server.posts).toEqual(["d2", "d3"]);
    } finally { jest.useRealTimers(); }
  });

  const toBarnB = () => { localStorage.setItem("equine_active_barn", "barn-b"); window.dispatchEvent(new StorageEvent("storage", { key: "equine_active_barn" })); };
  const toOther = () => {
    localStorage.setItem("equine_token", "access-o"); localStorage.setItem("equine_refresh_token", "refresh-o");
    window.dispatchEvent(new StorageEvent("storage", { key: "equine_token" }));
  };
  test.each([
    ["the active barn changed on another tab", "before", toBarnB, "g", false],
    ["the active barn changed on another tab", "after", toBarnB, "g", true],
    ["another account signed in on another tab", "before", toOther, "o", false],
    ["another account signed in on another tab", "after", toOther, "o", true],
  ])("two overlapping reads of the signed-in user that land after %s, %s the session is confirmed again, put nothing stale on it, and no read more is made", async (_name, _when, change, who, confirmedFirst) => {
    jest.useFakeTimers();
    try {
      let session;
      function Session() { session = useAuth(); return null; }
      render(<AuthProvider><Session /><Gate /><Gate2 /><CardWhenSignedIn /></AuthProvider>);
      await acceptBothPastTheWait();
      const stale = server.meQueue.splice(0);
      if (!confirmedFirst) server.holdNext = 1;  // the session's own read after the change waits until the stale two land
      act(() => { change(); });
      await waitFor(() => expect(server.meReads).toBe(4));  // that read has been sent
      if (confirmedFirst) await waitFor(() => expect(session.user?.id).toBe(who));
      for (const release of stale) { await act(async () => { release(); }); await settle(); }
      await releaseInOrder();  // the session's own, if it was held
      await waitFor(() => expect(session.user?.id).toBe(who));
      await settle();
      expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents");
      expect(screen.getByTestId("gate2")).toHaveTextContent("may not acknowledge a missed check");
      expect(server.meReads).toBe(4);  // the first session's own, the two accepts', and the new session's own
      expect(server.posts).toEqual(["d2", "d3"]);
    } finally { jest.useRealTimers(); }
  });

  // The lead's follow-up to #1870 (its known limit 3): the first accept's read of the signed-in user answers after five
  // seconds, the second offer's accept is sent once its control is back on, and the first read lands while that answer
  // is on its way. The read moves the session's identity version, so the client refuses the second answer's response,
  // although the server saved it. No toast says it failed; the card reads the user and the list, which show it.
  test("an accept whose response the client refuses, because an earlier accept's read of the signed-in user landed while it was on its way, shows no failure toast, and the card shows the answer", async () => {
    jest.useFakeTimers();
    try {
      mountSignedIn();
      await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
      server.holdNext = 1;  // the first accept's read of the signed-in user; any later read answers at once
      fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
      await waitFor(() => expect(server.meQueue).toHaveLength(1));
      await act(async () => { jest.advanceTimersByTime(5000); });
      const second = await screen.findByTestId("delegation-accept-d3");
      await waitFor(() => expect(second).not.toBeDisabled());
      server.holdAnswers = true;
      fireEvent.click(second);
      await waitFor(() => expect(server.answerQueue).toHaveLength(1));
      await releaseInOrder();  // the first read lands while the second answer is on its way
      await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
      server.holdAnswers = false;
      for (const release of server.answerQueue.splice(0)) { await act(async () => { release(); }); await settle(); }
      await waitFor(() => expect(screen.getByTestId("gate2")).toHaveTextContent("may acknowledge a missed check"));
      await waitFor(() => expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live"));
      await settle();
      expect(toast.error).not.toHaveBeenCalled();
      expect(toast.success).toHaveBeenCalledTimes(1);  // the first accept's "Accepted"; the second says nothing
      expect(server.posts).toEqual(["d2", "d3"]);
    } finally { jest.useRealTimers(); }
  });

  // The same for an error response: the second answer is saved but answered 503, and the first read lands while it is on
  // its way, so the client refuses that error too, as belonging to an earlier session. This pins the error path through
  // the real client: no toast says it failed, and the card shows the answer. (That the card goes by the client's mark,
  // not the wording, is pinned with the mocked client in DelegationCard.test.jsx.)
  test("an accept whose error response the client refuses, because an earlier accept's read of the signed-in user landed while it was on its way, shows no failure toast, and the card shows the answer", async () => {
    jest.useFakeTimers();
    try {
      mountSignedIn();
      await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may not resolve incidents"));
      server.holdNext = 1;
      fireEvent.click(await screen.findByTestId("delegation-accept-d2"));
      await waitFor(() => expect(server.meQueue).toHaveLength(1));
      await act(async () => { jest.advanceTimersByTime(5000); });
      const second = await screen.findByTestId("delegation-accept-d3");
      await waitFor(() => expect(second).not.toBeDisabled());
      server.holdAnswers = true; server.answer = "503";
      fireEvent.click(second);
      await waitFor(() => expect(server.answerQueue).toHaveLength(1));
      await releaseInOrder();
      await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
      server.holdAnswers = false;
      for (const release of server.answerQueue.splice(0)) { await act(async () => { release(); }); await settle(); }
      await waitFor(() => expect(screen.getByTestId("gate2")).toHaveTextContent("may acknowledge a missed check"));
      await waitFor(() => expect(screen.getByTestId("delegation-d3")).toHaveTextContent("live"));
      await settle();
      expect(toast.error).not.toHaveBeenCalled();
      expect(toast.success).toHaveBeenCalledTimes(1);
      expect(server.posts).toEqual(["d2", "d3"]);
    } finally { jest.useRealTimers(); }
  });

  // The lead's follow-up to #1870 (its known limit 2): a grant sent while the card's read of the signed-in user is out
  // would have its response refused when that read lands. Offer is held until the read is done, and then goes.
  test("a delegator's Offer is held while an accept's read of the signed-in user is out, and goes once that read is done", async () => {
    mockEditor.on = true; server.canDelegate = true;
    mountSignedIn();
    const accept = await screen.findByTestId("delegation-accept-d2");
    server.holdNext = 1;  // the accept's read of the signed-in user
    await waitFor(() => expect(screen.getByTestId("delegation-to")).toHaveTextContent("Gus Groom"));
    fireEvent.change(screen.getByTestId("delegation-to"), { target: { value: "g1" } });
    fireEvent.click(screen.getByTestId(`delegation-cap-${CAP2}`));
    fireEvent.change(screen.getByTestId("delegation-until"), { target: { value: "2026-12-20T18:00" } });
    fireEvent.change(screen.getByTestId("delegation-reason"), { target: { value: "Show weekend" } });
    fireEvent.click(accept);
    await waitFor(() => expect(server.meQueue).toHaveLength(1));
    fireEvent.click(screen.getByTestId("delegation-submit"));
    await act(async () => { await later(5); });
    expect(server.grants).toBe(0);  // not sent while the read is out
    for (const release of server.meQueue.splice(0)) await act(async () => { release(); await later(5); });
    await waitFor(() => expect(screen.getByTestId("gate")).toHaveTextContent("may resolve incidents"));
    await waitFor(() => expect(screen.getByTestId("delegation-submit")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("delegation-submit"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offered; it applies once they accept it"));
    expect(server.grants).toBe(1);
    expect(toast.error).not.toHaveBeenCalled();
    expect(server.posts).toEqual(["d2"]);
  });
});
