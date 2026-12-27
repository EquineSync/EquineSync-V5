// FF-39-R003: a screen that queues its barn's incident reports or bulk completions asks for that key while it is open,
// so work saved after the connection drops can still be stored encrypted.
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), patch: jest.fn(), get: jest.fn() } }));

import React, { useEffect } from "react";
import { act, render } from "@testing-library/react";
import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { TaskCompletionProtection } from "../lib/taskCompletionProtection";
import { importDraftKey } from "../lib/protectedDraftJournal";
import * as wq from "../lib/writeQueue";
import { useQueueKey } from "./useQueueKey";
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;

let openKey;
beforeEach(() => {
  wq.setWriteQueueContext(null);
  openKey = jest.spyOn(TaskCompletionProtection.prototype, "openKey").mockImplementation(async function (subject) {
    return { key: await importDraftKey(Buffer.alloc(32, 7).toString("base64")),
      binding: { draft_id: "fixture-" + subject, user_id: this.userId, barn_id: this.barnId, subject_id: subject } };
  });
});
afterEach(() => { wq.setWriteQueueContext(null); jest.restoreAllMocks(); });

const Screen = ({ kind }) => { useQueueKey(kind); return null; };
// As AuthContext does: the queue takes the signed-in account in an effect of its own, which runs after the screen's.
const SignedIn = ({ children }) => {
  useEffect(() => { wq.setWriteQueueContext({ id: "groom", barn_id: "barn" }); }, []);
  return children;
};
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0)); });

test("a screen that mounts with the signed-in account asks for its barn's queue key", async () => {
  render(<SignedIn><Screen kind="incident" /></SignedIn>);
  await settle();
  expect(openKey).toHaveBeenCalledWith("barn", undefined, "care_editor_incident_queue");
});

test("a key that could not be had is asked for again when the connection comes back", async () => {
  openKey.mockRejectedValueOnce(new Error("offline"));
  render(<SignedIn><Screen kind="task_bulk_complete" /></SignedIn>);
  await settle();
  expect(openKey).toHaveBeenCalledTimes(1);
  act(() => { window.dispatchEvent(new Event("online")); });
  await settle();
  expect(openKey).toHaveBeenCalledTimes(2);
  expect(openKey).toHaveBeenLastCalledWith("barn", undefined, "care_editor_bulk_completion_queue");
});

test("once the screen is closed, the connection coming back asks for nothing", async () => {
  const { unmount } = render(<SignedIn><Screen kind="incident" /></SignedIn>);
  await settle();
  unmount();
  openKey.mockClear();
  act(() => { window.dispatchEvent(new Event("online")); });
  await settle();
  expect(openKey).not.toHaveBeenCalled();
});
