import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useParticipantReply from "./useParticipantReply";
import { api } from "../lib/api";

let mockOptions;
const mockRecovery = {
  ready: true,
  inspectPreparedReply: jest.fn(),
  preserve: jest.fn(),
  dispatchPreparedReply: jest.fn(),
  complete: jest.fn(),
};
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: options => { mockOptions = options; return mockRecovery; } }));

let reply;
function Probe({ readCurrent = true, canReply = false }) {
  reply = useParticipantReply({ root: "root", parent: "original-parent", sourceVersion: "original-source", readCurrent, canReply });
  const available = typeof mockOptions.canSubmit === "function" ? mockOptions.canSubmit() : mockOptions.canSubmit !== false;
  return <><input aria-label="Retained input" value={reply.form.body} readOnly />
    <button disabled={!available} onClick={() => mockOptions.onSubmit()}>Current submit</button>
    <span data-testid="preparation">{reply.preparation}</span></>;
}
const retained = state => ({ form: { body: "SYNTHETIC retained original input", attachment_ids: [] }, pendingCreate: { request_id: "original-request", state } });
const restore = async value => { await act(async () => mockOptions.onRestore(value)); };
const currentValue = () => JSON.parse(JSON.stringify(mockOptions.value));
beforeEach(() => {
  jest.clearAllMocks(); mockRecovery.ready = true;
  mockRecovery.inspectPreparedReply.mockResolvedValue({ state: "prepared" });
  mockRecovery.preserve.mockResolvedValue(true); mockRecovery.dispatchPreparedReply.mockResolvedValue(true); mockRecovery.complete.mockResolvedValue(true);
  api.get.mockRejectedValue({ response: { status: 404 } }); api.post.mockRejectedValue(new Error("Controlled unknown response"));
});

test("pending uncertainty withdraws current submit while the current conversation read refreshes", async () => {
  const view = render(<Probe readCurrent />);
  const value = retained("unknown"); await restore(value);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeEnabled();
  view.rerender(<Probe readCurrent={false} />);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  await act(async () => expect(await mockOptions.onSubmit()).toBe(false));
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(currentValue()).toEqual(value);
  view.rerender(<Probe readCurrent />);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeEnabled();
});

test("verified prepared input cannot advertise submit after reply authority becomes read-only", async () => {
  const view = render(<Probe canReply />);
  const value = retained("prepared"); await restore(value);
  await waitFor(() => expect(screen.getByTestId("preparation")).toHaveTextContent("prepared"));
  expect(screen.getByRole("button", { name: "Current submit" })).toBeEnabled();
  view.rerender(<Probe canReply={false} />);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  await act(async () => expect(await mockOptions.onSubmit()).toBe(false));
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(mockRecovery.dispatchPreparedReply).not.toHaveBeenCalled();
  expect(currentValue()).toEqual(value);
});

test("read-only uncertain input retains only its exact original receipt check", async () => {
  render(<Probe canReply={false} />);
  const value = retained("unknown"); await restore(value);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Current submit" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(api.get).toHaveBeenCalledWith("/messages/conversation/reply-receipts", {
    _expectedUser: "owner", _expectedBarn: "barn", params: { conversation_id: "root", request_id: "original-request" },
  });
  expect(api.post).not.toHaveBeenCalled(); expect(mockRecovery.preserve).not.toHaveBeenCalled();
  expect(mockRecovery.dispatchPreparedReply).not.toHaveBeenCalled(); expect(mockRecovery.complete).not.toHaveBeenCalled();
  expect(currentValue()).toEqual(value);
});

test("pending input without an original request identity does not advertise an executable check", async () => {
  render(<Probe canReply={false} />);
  const value = retained("unknown"); delete value.pendingCreate.request_id; await restore(value);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  await act(async () => expect(await mockOptions.onSubmit()).toBe(false));
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled(); expect(currentValue()).toEqual(value);
});

test("uncertain input does not advertise current submit before private recovery is ready", async () => {
  mockRecovery.ready = false;
  const view = render(<Probe canReply={false} />); const value = retained("unknown"); await restore(value);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  mockRecovery.ready = true; view.rerender(<Probe canReply={false} />);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeEnabled();
  expect(currentValue()).toEqual(value); expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("ordinary unsent input requires ready recovery and the current conversation before advertising submit", async () => {
  mockRecovery.ready = false;
  const view = render(<Probe canReply />);
  const value = { form: { body: "SYNTHETIC ordinary unsent input", attachment_ids: [] }, pendingCreate: null }; await restore(value);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  mockRecovery.ready = true; view.rerender(<Probe canReply />);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeEnabled();
  view.rerender(<Probe readCurrent={false} canReply />);
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  expect(currentValue()).toEqual(value); expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("current submit withdraws during an in-flight exact receipt check without changing its pending input", async () => {
  let resolve; api.get.mockImplementation(() => new Promise(done => { resolve = done; }));
  render(<Probe canReply={false} />); const value = retained("unknown"); await restore(value);
  fireEvent.click(screen.getByRole("button", { name: "Current submit" }));
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  expect(currentValue()).toEqual(value);
  await act(async () => resolve({ data: {} }));
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
  expect(mockRecovery.complete).not.toHaveBeenCalled(); expect(currentValue()).toEqual(value);
});

test("a recorded reply with no pending original does not advertise submit even if the parent capability remains true", async () => {
  api.get.mockResolvedValue({ data: { state: "completed", result: { id: "reply", conversation_id: "root", parent_message_id: "original-parent" }, outcome: "stored_in_app", notification: { status: "not_emitted" }, external_channels: "not_requested" } });
  render(<Probe canReply />); await restore(retained("unknown"));
  fireEvent.click(screen.getByRole("button", { name: "Current submit" }));
  await waitFor(() => expect(reply.recorded).toBe(true));
  expect(screen.getByRole("button", { name: "Current submit" })).toBeDisabled();
  expect(mockOptions.value.pendingCreate).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});
