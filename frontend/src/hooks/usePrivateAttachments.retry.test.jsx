// FF-28-R010 PR 1: when the private file list can't be opened, retry() opens it again, so a composer whose Send is
// held until its files are checked has a way forward without reloading the page.
import React from "react";
import { act, render, screen } from "@testing-library/react";

const mockOpens = { results: [], sessions: [], offline: false, preserving: null };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: {}, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: () => () => {} }));
jest.mock("../lib/privateAttachments", () => ({ PrivateAttachmentSession: class {
  constructor() { this.locked = false; mockOpens.sessions.push(this); }
  open() { this.listedOffline = mockOpens.offline; return mockOpens.results.shift()(); }
  lock() { this.locked = true; }
  preserve() { return new Promise((resolve) => { mockOpens.preserving = resolve; }); }
  list() { this.listedOffline = mockOpens.offline; return mockOpens.listFails ? Promise.reject(new Error(mockOpens.listFails)) : Promise.resolve(mockOpens.listed || []); }
} }));

import usePrivateAttachments from "./usePrivateAttachments";

let latest = null;
function Probe() {
  latest = usePrivateAttachments({ adapter: "message_composer" });
  return <p data-testid="probe">{latest.ready ? `ready ${latest.files.map((f) => f.name).join(",")}${latest.offline ? " offline" : ""}${latest.busy ? " busy" : ""}` : latest.error || "opening"}</p>;
}

beforeEach(() => { Object.assign(mockOpens, { results: [], sessions: [], offline: false, preserving: null, listed: null, listFails: "" }); latest = null; });

test("retry opens the file list again after it couldn't be opened", async () => {
  mockOpens.results.push(() => Promise.reject(new Error("The private files couldn't be opened.")));
  mockOpens.results.push(() => Promise.resolve([{ attachment_id: "f1", name: "report.pdf", state: "ready" }]));
  await act(async () => { render(<Probe />); });
  expect(screen.getByTestId("probe")).toHaveTextContent("The private files couldn't be opened.");
  await act(async () => { latest.retry(); });
  expect(screen.getByTestId("probe")).toHaveTextContent("ready report.pdf");
  expect(mockOpens.sessions).toHaveLength(2);
  expect(mockOpens.sessions[0].locked).toBe(true);   // the failed session is closed, not left open beside the new one
});

test("an answer from the session retry replaced is ignored", async () => {
  let late;
  mockOpens.results.push(() => new Promise((resolve) => { late = resolve; }));
  mockOpens.results.push(() => Promise.resolve([{ attachment_id: "f2", name: "xray.png", state: "ready" }]));
  await act(async () => { render(<Probe />); });
  await act(async () => { latest.retry(); });
  await act(async () => { late([{ attachment_id: "old", name: "stale.pdf", state: "ready" }]); });
  expect(screen.getByTestId("probe")).toHaveTextContent("ready xray.png");
});

test("the hook says when the file list was read without the server, even when it is empty", async () => {
  mockOpens.offline = true;
  mockOpens.results.push(() => Promise.resolve([]));
  await act(async () => { render(<Probe />); });
  expect(screen.getByTestId("probe")).toHaveTextContent("ready offline");
  mockOpens.offline = false;
  mockOpens.results.push(() => Promise.resolve([]));
  await act(async () => { latest.retry(); });
  expect(screen.getByTestId("probe")).toHaveTextContent(/^ready$/);
});

test("retry while a file is being preserved doesn't leave the files busy for good", async () => {
  mockOpens.results.push(() => Promise.resolve([]));
  mockOpens.results.push(() => Promise.resolve([{ attachment_id: "f1", name: "report.pdf", state: "ready" }]));
  await act(async () => { render(<Probe />); });
  let preserving;
  await act(async () => { preserving = latest.preserve(new File(["%PDF"], "a.pdf")).catch((e) => e); });
  expect(screen.getByTestId("probe")).toHaveTextContent("ready busy");
  await act(async () => { latest.retry(); });
  await act(async () => { mockOpens.preserving({ attachment_id: "a" }); await preserving; });
  expect(screen.getByTestId("probe")).toHaveTextContent(/^ready report\.pdf$/);
});

test("after an action, the hook says whether the list was read without the server", async () => {
  mockOpens.results.push(() => Promise.resolve([]));
  await act(async () => { render(<Probe />); });
  mockOpens.offline = true;   // the connection drops before the action's list is read
  await act(async () => { const kept = latest.preserve(new File(["%PDF"], "a.pdf")); mockOpens.preserving({ attachment_id: "a" }); await kept; });
  expect(screen.getByTestId("probe")).toHaveTextContent(/^ready offline$/);
});

test("refresh reads the list again in the same session, and counts the read", async () => {
  mockOpens.results.push(() => Promise.resolve([]));
  await act(async () => { render(<Probe />); });
  const reads = latest.reads;
  expect(reads).toBe(1);   // the open's own read counts
  mockOpens.listed = [{ attachment_id: "f9", name: "xray.png", state: "ready" }];
  await act(async () => { await latest.refresh(); });
  expect(screen.getByTestId("probe")).toHaveTextContent(/^ready xray\.png$/);
  expect(latest.reads).toBe(reads + 1);
  expect(mockOpens.sessions).toHaveLength(1);
});

test("a later list read with the server clears offline", async () => {
  mockOpens.offline = true;
  mockOpens.results.push(() => Promise.resolve([]));
  await act(async () => { render(<Probe />); });
  expect(screen.getByTestId("probe")).toHaveTextContent("ready offline");
  mockOpens.offline = false;
  await act(async () => { await latest.refresh(); });
  expect(screen.getByTestId("probe")).toHaveTextContent(/^ready$/);
});

test("a refresh that fails says so, counts no read, and leaves nothing busy", async () => {
  mockOpens.results.push(() => Promise.resolve([{ attachment_id: "f1", name: "report.pdf", state: "ready" }]));
  await act(async () => { render(<Probe />); });
  const reads = latest.reads;
  mockOpens.listFails = "The private files couldn't be read.";
  await act(async () => { await latest.refresh().catch(() => {}); });
  expect(latest.error).toBe("The private files couldn't be read.");
  expect(latest.reads).toBe(reads);
  expect(latest.busy).toBe(false);
});
