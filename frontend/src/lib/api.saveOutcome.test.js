// FF-39-R004: the client tells the connection banner what became of a press made without a connection.
import { api } from "./api";
import { SAVE_OUTCOME_EVENT } from "./saveOutcome";

const setOnline = (value) => Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => value });
// Plain functions: the test setup resets jest.fn implementations before each test.
const lost = (config) => Object.assign(new Error("Network Error"), { config, code: "ERR_NETWORK" });
const noAnswer = async (config) => { throw lost(config); };
// The connection drops while the request is out: it left online, and the browser reports none once it has failed.
const dropsWhileOut = async (config) => { setOnline(false); throw lost(config); };
const answers = (status) => async (config) => {
  if (status < 400) return { config, status, data: {}, headers: {} };
  throw { config, response: { status, data: { detail: "Refused" } } };
};
let heard;
const listen = (event) => heard.push(event.detail);
beforeEach(() => { heard = []; window.addEventListener(SAVE_OUTCOME_EVENT, listen); });
afterEach(() => { window.removeEventListener(SAVE_OUTCOME_EVENT, listen); setOnline(true); });

test("a save pressed with no connection is reported as not sent, and the caller still gets its failure", async () => {
  setOnline(false);
  await expect(api.post("/horses", { name: "Ladybug" }, { adapter: noAnswer })).rejects.toMatchObject({ code: "ERR_NETWORK" });
  await expect(api.patch("/horses/h1", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.delete("/horses/h1/notes/n1", { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  expect(heard).toEqual(["unsent", "unsent", "unsent"]);
});

test("a save whose connection dropped while it was out is reported as unconfirmed, never as not sent", async () => {
  await expect(api.put("/settings/notifications", {}, { adapter: dropsWhileOut })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  expect(heard).toEqual(["unconfirmed"]);
});

test("with the browser still reporting a connection, a lost answer is left to the page", async () => {
  await expect(api.post("/horses", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  expect(heard).toEqual([]);
});

test("any answer from the server, a refusal included, is reported as answered", async () => {
  await api.post("/horses", {}, { adapter: answers(200) });
  await expect(api.post("/horses", {}, { adapter: answers(422) })).rejects.toMatchObject({ response: { status: 422 } });
  expect(heard).toEqual(["answered", "answered"]);
});

test("reads, queued work, private copies, page events, read marks and cancelled requests say nothing", async () => {
  setOnline(false);
  await expect(api.get("/horses", { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.post("/tasks/t1/complete", {}, { adapter: noAnswer, _queued: true })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.put("/recovery-drafts/d1", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.post("/recovery-drafts/open", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.post("/events", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.post("/notifications/n1/read", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.post("/invoices/i1/viewed", {}, { adapter: noAnswer })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  await expect(api.post("/messages/m1/read", {}, { adapter: noAnswer, _background: true })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  const cancelled = async (config) => { throw Object.assign(new Error("canceled"), { config, code: "ERR_CANCELED" }); };
  await expect(api.post("/horses", {}, { adapter: cancelled })).rejects.toMatchObject({ code: expect.stringMatching(/^ERR_/) });
  expect(heard).toEqual([]);
});
