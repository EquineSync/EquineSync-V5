// FF-28-R010 PR 1: when the private file list can't be opened, retry() opens it again, so a composer whose Send is
// held until its files are checked has a way forward without reloading the page.
import React from "react";
import { act, render, screen } from "@testing-library/react";

const mockOpens = { results: [], sessions: [] };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: {}, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: () => () => {} }));
jest.mock("../lib/privateAttachments", () => ({ PrivateAttachmentSession: class {
  constructor() { this.locked = false; mockOpens.sessions.push(this); }
  open() { return mockOpens.results.shift()(); }
  lock() { this.locked = true; }
} }));

import usePrivateAttachments from "./usePrivateAttachments";

let latest = null;
function Probe() {
  latest = usePrivateAttachments({ adapter: "message_composer" });
  return <p data-testid="probe">{latest.ready ? `ready ${latest.files.map((f) => f.name).join(",")}` : latest.error || "opening"}</p>;
}

beforeEach(() => { mockOpens.results = []; mockOpens.sessions = []; latest = null; });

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
