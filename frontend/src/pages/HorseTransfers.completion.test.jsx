// UI behavior fixtures only. These spies are not source authority, registered
// adapters, Identity/shared proofs, HTTP integration or family acceptance.
import React, { StrictMode } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import HorseTransfers, { HorseOwnershipCompletion, HorseOwnershipCompletionControls,
  freezeOwnershipCompletionOperation, ownershipCompletionTransport, ownershipCompletionResult,
  ownershipCompletionReceiptRequest, hasCommittedOwnershipEffect } from "./HorseTransfers";
import useRegisteredEditor from "../hooks/useRegisteredEditor";
import { api } from "../lib/api";

jest.mock("../hooks/useRegisteredEditor", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "recipient", role: "horse_owner", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "" }));

const committed = () => ({ effect: "ownership", effect_state: "committed", operation_id: "operation-a", proof_id: "proof-a" });
const preclaimRejection = () => ({ response: { data: { detail: { code: "editor_command_rejected" } } } });
const editorFixture = overrides => ({
  pending: false, pendingAttempt: null, busy: false, locked: false, disabled: false, error: "",
  capture: jest.fn(() => () => true), execute: jest.fn(), check: jest.fn(), ...overrides,
});

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset(); useRegisteredEditor.mockReset();
  useRegisteredEditor.mockImplementation(() => editorFixture({ disabled: true }));
});

const originalOperation = (action = "accept") => ({
  action, request_id: "original_request-01", original_scope: { actor_id: "original-actor", barn_id: "original-barn" },
  context: { subject_id: "original-horse", record_id: action === "accept" ? "original-transfer" : "new", source_version: "reviewed-source:v1" },
  base_version: "a".repeat(64), data: action === "accept" ? { reason: "  Keep original input\n" }
    : { to_owner_id: "new-owner", reason: "  Keep original input\n", effective_date: null },
});

test.each(["accept", "complete"])("%s transport binds both routes to the immutable original scope/context/base/input", action => {
  const original = originalOperation(action);
  const expected = JSON.parse(JSON.stringify(original));
  const transport = ownershipCompletionTransport(original);
  original.original_scope.actor_id = "later-actor";
  original.original_scope.barn_id = "later-barn";
  original.context.subject_id = "later-horse";
  original.context.record_id = "later-transfer";
  original.data.reason = "edited after dispatch";
  original.base_version = "b".repeat(64); original.request_id = "replacement-request";
  const prefix = action === "accept" ? "/horse-transfers" : "";
  const url = `${prefix}/editor-commands/horse_ownership_completion/${action}`;
  expect(transport.post).toEqual({ url, body: {
    request_id: expected.request_id, original_scope: expected.original_scope, context: expected.context,
    base_version: expected.base_version, data: expected.data,
  } });
  expect(transport.get).toEqual({ url: `${url}/${encodeURIComponent(expected.request_id)}`, config: {
    params: { original_actor_id: "original-actor", original_barn_id: "original-barn" },
  } });
  expect(transport.operation).toEqual(expected);
  expect(Reflect.set(transport.operation, "request_id", "changed")).toBe(false);
  expect(Reflect.set(transport.post.body.original_scope, "barn_id", "changed")).toBe(false);
  expect(Reflect.set(transport.post.body.context, "subject_id", "changed")).toBe(false);
  expect(Reflect.set(transport.post.body.data, "reason", "changed")).toBe(false);
  expect(ownershipCompletionTransport(JSON.parse(JSON.stringify(transport.operation)))).toEqual(transport);
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test.each(["accept", "complete"])("%s receipt lookup restores only the original nested pending scope", action => {
  const pending = { request_id: "original_request-01", action, state: "unknown",
    original_scope: { actor_id: "original-actor", barn_id: "original-barn" } };
  const saved = JSON.stringify(pending);
  const request = ownershipCompletionReceiptRequest(JSON.parse(saved));
  pending.original_scope.actor_id = "later-reader"; pending.original_scope.barn_id = "later-barn";
  expect(request).toEqual(ownershipCompletionTransport(originalOperation(action)).get);
  expect(ownershipCompletionReceiptRequest(JSON.parse(saved))).toEqual(request);
  expect(Reflect.set(request.config.params, "original_barn_id", "later-barn")).toBe(false);
  expect(api.post).not.toHaveBeenCalled(); expect(api.get).not.toHaveBeenCalled();
});

test.each([
  { request_id: "legacy", action: "accept", state: "unknown" },
  { request_id: "old-request", action: "accept", state: "unknown", original_scope: null },
  { request_id: "old-request", action: "accept", state: "unknown", original_scope: { actor_id: "old" } },
  { request_id: "old-request", action: "accept", state: "pending", original_scope: { actor_id: "old", barn_id: "barn" } },
  { request_id: "old-request", action: "accept", state: "unknown", original_scope: { actor_id: "old", barn_id: "barn" }, originalOperation: {} },
])("unbound or widened pending marker stays untouched and cannot select another scope (%#)", pending => {
  const saved = JSON.stringify(pending);
  expect(() => ownershipCompletionReceiptRequest(pending)).toThrow(/selectors are unavailable/);
  expect(JSON.stringify(pending)).toBe(saved);
  expect(api.post).not.toHaveBeenCalled(); expect(api.get).not.toHaveBeenCalled();
});

test.each([
  ["legacy intent without original snapshot", () => ({ pendingCreate: { request_id: "old", action: "accept" }, baseVersion: "a".repeat(64) })],
  ["missing original actor", () => { const x = originalOperation(); delete x.original_scope.actor_id; return x; }],
  ["extra scope authority field", () => { const x = originalOperation(); x.original_scope.authorized = true; return x; }],
  ["unbound source version", () => { const x = originalOperation(); x.context.source_version = null; return x; }],
  ["unknown action", () => ({ ...originalOperation(), action: "move" })],
  ["unreviewed base", () => ({ ...originalOperation(), base_version: "new" })],
  ["normalized uppercase base", () => ({ ...originalOperation(), base_version: "A".repeat(64) })],
  ["base with trailing LF", () => ({ ...originalOperation(), base_version: `${"a".repeat(64)}\n` })],
  ["base with trailing CRLF", () => ({ ...originalOperation(), base_version: `${"a".repeat(64)}\r\n` })],
  ["accept with new record", () => { const x = originalOperation(); x.context.record_id = "new"; return x; }],
  ["complete with existing transfer context", () => { const x = originalOperation("complete"); x.context.record_id = "existing"; return x; }],
  ["accept with ownership fields", () => { const x = originalOperation(); x.data.to_owner_id = "other"; return x; }],
  ["complete without reason", () => { const x = originalOperation("complete"); delete x.data.reason; return x; }],
  ["complete without recipient", () => { const x = originalOperation("complete"); delete x.data.to_owner_id; return x; }],
  ["oversized reason", () => { const x = originalOperation(); x.data.reason = "r".repeat(2001); return x; }],
  ["oversized effective date", () => { const x = originalOperation("complete"); x.data.effective_date = "d".repeat(129); return x; }],
  ["non-JSON hidden input", () => { const x = originalOperation(); Object.defineProperty(x.data, "reason", { value: "hidden", enumerable: false }); return x; }],
])("%s stays held without deriving a replacement operation", (_name, make) => {
  expect(() => ownershipCompletionTransport(make())).toThrow(/original ownership operation is unavailable/);
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test.each(["Ab0_-Z", "A".repeat(128)])("Care request-ID boundary is preserved by POST and restored GET (%#)", requestId => {
  for (const action of ["accept", "complete"]) {
    const original = { ...originalOperation(action), request_id: requestId };
    const transport = ownershipCompletionTransport(original);
    const restored = ownershipCompletionReceiptRequest({ request_id: requestId, action, state: "unknown", original_scope: original.original_scope });
    expect(transport.post.body.request_id).toBe(requestId);
    expect(restored).toEqual(transport.get);
    expect(restored.url.endsWith(`/${requestId}`)).toBe(true);
  }
});

test.each(["", "short", "A".repeat(129), "original/request +?", "space id", "plus+id", "query?id", "unicode_é", "abc123\n", 123456, null])(
  "invalid original request ID cannot build either request or be normalized (%#)", requestId => {
    const original = { ...originalOperation(), request_id: requestId };
    const pending = { request_id: requestId, action: "accept", state: "unknown", original_scope: original.original_scope };
    expect(() => freezeOwnershipCompletionOperation(original)).toThrow(/original ownership operation is unavailable/);
    expect(() => ownershipCompletionReceiptRequest(pending)).toThrow(/selectors are unavailable/);
    expect(original.request_id).toBe(requestId); expect(pending.request_id).toBe(requestId);
    expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  },
);

test.each(["v", "s".repeat(128)])("source-version boundary retains exact bytes (%#)", sourceVersion => {
  const original = originalOperation(); original.context.source_version = sourceVersion;
  expect(freezeOwnershipCompletionOperation(original).context.source_version).toBe(sourceVersion);
});

test.each(["", " \t\n", "s".repeat(129), "s".repeat(256), null])("invalid source-version bound remains held (%#)", sourceVersion => {
  const original = originalOperation(); original.context.source_version = sourceVersion;
  expect(() => freezeOwnershipCompletionOperation(original)).toThrow(/original ownership operation is unavailable/);
  expect(original.context.source_version).toBe(sourceVersion);
});

test("admitted optional fields and bounds preserve exact reviewed bytes without defaults", () => {
  const accept = originalOperation(); accept.data = {};
  expect(freezeOwnershipCompletionOperation(accept).data).toEqual({});
  const complete = originalOperation("complete");
  complete.data.reason = "r".repeat(2000); complete.data.effective_date = "d".repeat(128);
  expect(freezeOwnershipCompletionOperation(complete).data).toEqual(complete.data);
  delete complete.data.effective_date;
  expect(freezeOwnershipCompletionOperation(complete).data).not.toHaveProperty("effective_date");
});

test("actual P0 completed response needs no legacy transport echoes and projects only public effect fields", () => {
  const response = { state: "completed", result: committed() };
  expect(ownershipCompletionResult(response)).toEqual(committed());
  expect(ownershipCompletionResult(response)).not.toBe(response.result);
});

test.each([
  undefined, { state: "pending" }, { state: "unknown", result: committed() },
  { state: "rejected", result: committed() }, { state: "completed", result: {} },
  { state: "completed", result: { ...committed(), private_notes: "private" } },
  { state: "completed", result: committed(), operation: { fingerprint: "private" } },
  { state: "completed", result: committed(), request_id: "legacy-echo" },
])("incomplete or widened P0 response does not establish completion (%#)", response => {
  expect(ownershipCompletionResult(response)).toBeNull();
});

test("mounting controls never accepts or checks automatically", () => {
  const editor = editorFixture();
  render(<StrictMode><HorseOwnershipCompletionControls editor={editor} /></StrictMode>);
  expect(editor.execute).not.toHaveBeenCalled();
  expect(editor.check).not.toHaveBeenCalled();
});

test("lost acknowledgement holds the original action and subsequent clicks only check", async () => {
  const original = { request_id: "original-attempt", action: "accept", state: "unknown" };
  const editor = editorFixture({ execute: jest.fn().mockRejectedValue(new Error("Lost reply")),
    check: jest.fn().mockResolvedValue(null) });
  const view = render(<HorseOwnershipCompletionControls editor={editor} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  fireEvent.click(screen.getByRole("button"));
  await screen.findByText(/Ownership acceptance is not confirmed/);
  expect(editor.execute).toHaveBeenCalledTimes(1);
  expect(editor.execute).toHaveBeenCalledWith("accept", {});
  view.rerender(<HorseOwnershipCompletionControls editor={{ ...editor, pending: true, pendingAttempt: original, disabled: true }} />);
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await waitFor(() => expect(editor.check).toHaveBeenCalledTimes(1));
  expect(editor.execute).toHaveBeenCalledTimes(1);
  expect(original).toEqual({ request_id: "original-attempt", action: "accept", state: "unknown" });
});

test("restored unknown stays check-only even when its original check is unavailable", async () => {
  const editor = editorFixture({ pending: true, disabled: true,
    pendingAttempt: { request_id: "restored-original", action: "accept", state: "unknown" },
    check: jest.fn().mockRejectedValue(new Error("Receipt unavailable")) });
  render(<HorseOwnershipCompletionControls editor={editor} />);
  expect(editor.check).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await screen.findByText(/Ownership acceptance is not confirmed/);
  expect(editor.execute).not.toHaveBeenCalled();
  expect(editor.pendingAttempt.request_id).toBe("restored-original");
});

test("hook-consumed preclaim rejection returning null with no pending attempt permits review and another explicit action", async () => {
  const onCompleted = jest.fn();
  const editor = editorFixture({ error: "Review the request before trying again.", execute: jest.fn().mockResolvedValue(null) });
  render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Accept ownership" })).toBeEnabled());
  expect(screen.queryByRole("button", { name: "Check original acceptance" })).not.toBeInTheDocument();
  expect(screen.queryByText(/Acceptance was not recorded/)).not.toBeInTheDocument(); // null is not proof
  expect(onCompleted).not.toHaveBeenCalled(); expect(editor.check).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  await waitFor(() => expect(editor.execute).toHaveBeenCalledTimes(2));
});

test("unknown null follows the hook's retained pending identity and checks without another execute", async () => {
  let resolve;
  const original = { request_id: "original-unknown", action: "accept", state: "unknown" };
  const editor = editorFixture({ execute: jest.fn(() => new Promise(r => { resolve = r; })),
    check: jest.fn().mockResolvedValue(null) });
  const onCompleted = jest.fn();
  const view = render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  // Model the real hook: it preserves/retains the original attempt before its
  // execute promise resolves null for a lost acknowledgement.
  view.rerender(<HorseOwnershipCompletionControls editor={{ ...editor, pending: true, pendingAttempt: original, disabled: true }} onCompleted={onCompleted} />);
  await act(async () => resolve(null));
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await screen.findByText(/Ownership acceptance is not confirmed/);
  expect(editor.check).toHaveBeenCalledTimes(1); expect(editor.execute).toHaveBeenCalledTimes(1);
  // A check's null response cannot erase the independently held original.
  view.rerender(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  expect(screen.getByRole("button", { name: "Check original acceptance" })).toBeEnabled();
  expect(onCompleted).not.toHaveBeenCalled();
  expect(original.request_id).toBe("original-unknown");
});

test("an explicit thrown preclaim rejection with no existing attempt permits review", async () => {
  const editor = editorFixture({ execute: jest.fn().mockRejectedValue(preclaimRejection()) });
  render(<HorseOwnershipCompletionControls editor={editor} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  await screen.findByText(/Acceptance was not recorded/);
  expect(screen.getByRole("button", { name: "Accept ownership" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  await waitFor(() => expect(editor.execute).toHaveBeenCalledTimes(2));
  expect(editor.check).not.toHaveBeenCalled();
});

test("a preclaim code on an original receipt check cannot release that attempt", async () => {
  const original = { request_id: "original-check", action: "accept", state: "unknown" };
  const editor = editorFixture({ pendingAttempt: original, check: jest.fn().mockRejectedValue(preclaimRejection()) });
  const view = render(<HorseOwnershipCompletionControls editor={editor} />);
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await screen.findByText(/Ownership acceptance is not confirmed/);
  view.rerender(<HorseOwnershipCompletionControls editor={{ ...editor, pending: false, pendingAttempt: null }} />);
  expect(screen.getByRole("button", { name: "Check original acceptance" })).toBeEnabled();
  expect(screen.queryByText(/Acceptance was not recorded/)).not.toBeInTheDocument();
  expect(editor.execute).not.toHaveBeenCalled(); expect(original.request_id).toBe("original-check");
});

test("a preclaim code after the hook retains an attempt cannot claim no effect", async () => {
  let reject;
  const editor = editorFixture({ execute: jest.fn(() => new Promise((_resolve, r) => { reject = r; })) });
  const view = render(<HorseOwnershipCompletionControls editor={editor} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  view.rerender(<HorseOwnershipCompletionControls editor={{ ...editor, pending: true,
    pendingAttempt: { request_id: "retained-claim", action: "accept", state: "unknown" } }} />);
  await act(async () => reject(preclaimRejection()));
  await screen.findByText(/Ownership acceptance is not confirmed/);
  view.rerender(<HorseOwnershipCompletionControls editor={editor} />);
  expect(screen.getByRole("button", { name: "Check original acceptance" })).toBeEnabled();
  expect(screen.queryByText(/Acceptance was not recorded/)).not.toBeInTheDocument();
  expect(editor.execute).toHaveBeenCalledTimes(1);
});

test.each([
  ["missing response", undefined],
  ["generic accepted status", { status: "accepted", id: "transfer-a" }],
  ["different effect", { ...committed(), effect: "facility" }],
  ["pending effect", { ...committed(), effect_state: "pending" }],
  ["missing operation", { ...committed(), operation_id: undefined }],
  ["blank operation", { ...committed(), operation_id: "  " }],
  ["missing proof", { ...committed(), proof_id: undefined }],
  ["non-string proof", { ...committed(), proof_id: true }],
  ["blank proof", { ...committed(), proof_id: "  " }],
  ["oversized operation", { ...committed(), operation_id: "x".repeat(257) }],
  ["oversized proof", { ...committed(), proof_id: "x".repeat(257) }],
  ["extra private result", { ...committed(), private_notes: "Must not forward" }],
  ["extra result field", { ...committed(), accepted: true }],
  ["non-enumerable private result", Object.defineProperty(committed(), "private_notes", { value: "Must not forward" })],
  ["array result", [committed()]],
])("%s cannot announce completion or allow a replacement acceptance", async (_name, result) => {
  const onCompleted = jest.fn();
  const editor = editorFixture({ execute: jest.fn().mockResolvedValue({ data: result }), check: jest.fn().mockResolvedValue(null) });
  render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  await screen.findByText(/Ownership acceptance is not confirmed/);
  expect(onCompleted).not.toHaveBeenCalled();
  // Even if a generic hook has cleared pending, this control cannot issue a
  // second acceptance after an inadequate domain result.
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await waitFor(() => expect(editor.check).toHaveBeenCalledTimes(1));
  expect(editor.execute).toHaveBeenCalledTimes(1);
});

test("bounded IDs retain their original bytes and only the four approved fields reach the callback", async () => {
  const result = { ...committed(), operation_id: ` ${"o".repeat(254)} `, proof_id: "p".repeat(256) };
  const onCompleted = jest.fn();
  const editor = editorFixture({ check: jest.fn().mockResolvedValue({ data: result }), pending: true });
  render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
  expect(onCompleted).toHaveBeenCalledWith(result);
  expect(onCompleted.mock.calls[0][0]).not.toBe(result);
  expect(Reflect.ownKeys(onCompleted.mock.calls[0][0]).sort()).toEqual(["effect", "effect_state", "operation_id", "proof_id"]);
});

test("a committed ownership fixture can notify once and never repeats after refresh failure", async () => {
  const result = committed();
  const onCompleted = jest.fn().mockRejectedValue(new Error("Refresh failed"));
  const editor = editorFixture({ pending: true, disabled: true, check: jest.fn().mockResolvedValue({ data: result }) });
  render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  await screen.findByText(/Refresh the record; do not submit it again/);
  expect(onCompleted).toHaveBeenCalledTimes(1);
  expect(onCompleted).toHaveBeenCalledWith(result);
  const button = screen.getByRole("button", { name: "Ownership completion recorded" });
  expect(button).toBeDisabled(); fireEvent.click(button);
  expect(editor.check).toHaveBeenCalledTimes(1);
  expect(editor.execute).not.toHaveBeenCalled();
});

test("an invalidated context capture holds the original attempt and suppresses its late result", async () => {
  let resolve;
  let current = true;
  const original = { request_id: "original-attempt", action: "accept", state: "unknown" };
  const editor = editorFixture({ pending: true, pendingAttempt: original,
    capture: () => () => current, check: jest.fn(() => new Promise(r => { resolve = r; })) });
  const onCompleted = jest.fn();
  const view = render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  current = false;
  view.rerender(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  await act(async () => resolve({ data: committed() }));
  expect(onCompleted).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Check original acceptance" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("held in its original context");
  expect(original).toEqual({ request_id: "original-attempt", action: "accept", state: "unknown" });
  expect(editor.execute).not.toHaveBeenCalled();
  current = true;
  view.rerender(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  expect(screen.getByRole("button", { name: "Check original acceptance" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Reopen it there");
});

test("an editor lock alone suppresses an outstanding result and hides prior-context errors", async () => {
  let resolve;
  const editor = editorFixture({ pending: true, error: "Prior-context detail",
    check: jest.fn(() => new Promise(r => { resolve = r; })) });
  const onCompleted = jest.fn();
  const view = render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Check original acceptance" }));
  view.rerender(<HorseOwnershipCompletionControls editor={{ ...editor, locked: true }} onCompleted={onCompleted} />);
  await act(async () => resolve({ data: committed() }));
  expect(onCompleted).not.toHaveBeenCalled();
  expect(screen.queryByText("Prior-context detail")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Check original acceptance" })).toBeDisabled();
  expect(editor.execute).not.toHaveBeenCalled();
});

test("unmount suppresses the prior acceptance result", async () => {
  let resolve;
  const editor = editorFixture({ execute: jest.fn(() => new Promise(r => { resolve = r; })) });
  const onCompleted = jest.fn();
  const view = render(<HorseOwnershipCompletionControls editor={editor} onCompleted={onCompleted} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept ownership" }));
  view.unmount();
  await act(async () => resolve({ data: committed() }));
  expect(onCompleted).not.toHaveBeenCalled();
});

test.each([
  ["locked original", { locked: true, pending: true }],
  ["busy editor", { busy: true }],
  ["unavailable recovery", { disabled: true }],
  ["missing context capture", { capture: undefined }],
])("%s cannot dispatch", (_name, state) => {
  const editor = editorFixture(state);
  render(<HorseOwnershipCompletionControls editor={editor} />);
  expect(screen.getByRole("button")).toBeDisabled();
  fireEvent.click(screen.getByRole("button"));
  expect(editor.execute).not.toHaveBeenCalled(); expect(editor.check).not.toHaveBeenCalled();
});

test("unbound wrapper cannot be activated by a caller flag or an invented source view", () => {
  render(<HorseOwnershipCompletion horseId="horse-a" transferId="transfer-a" ready enabled
    sourceView={{ base_version: "invented", source_version: "invented", available: true }} />);
  expect(screen.getByText(/unavailable until its source and recovery contracts are connected/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Accept ownership" })).toBeDisabled();
  const options = useRegisteredEditor.mock.calls[0][0];
  expect(options).toMatchObject({ adapter: "horse_ownership_completion", routePrefix: "/horse-transfers",
    subjectId: "horse-a", recordId: "transfer-a", enabled: false, sourceVersion: null, baseVersion: null,
    retainOriginalScope: true, validateDomainResult: hasCommittedOwnershipEffect });
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

// Option consumption only: the mocked hook does not establish captured-attempt
// binding, transport behavior, or integration with Care's new implementation.
test.each([
  ["exact committed result", committed(), true],
  ["extra private field", { ...committed(), private_detail: "not visible" }, false],
  ["missing proof", { effect: "ownership", effect_state: "committed", operation_id: "operation-a" }, false],
  ["unknown outcome", { ...committed(), effect_state: "unknown" }, false],
  ["different effect", { ...committed(), effect: "care" }, false],
  ["absent result", null, false],
])("dormant hook receives a closed result validator: %s", (_name, result, accepted) => {
  render(<HorseOwnershipCompletion horseId="horse-a" transferId="transfer-a" />);
  const options = useRegisteredEditor.mock.calls[0][0];
  expect(options.retainOriginalScope).toBe(true);
  expect(options.validateDomainResult).toBe(hasCommittedOwnershipEffect);
  expect(options.validateDomainResult(result)).toBe(accepted);
  expect(options.enabled).toBe(false);
  expect(options.sourceVersion).toBeNull(); expect(options.baseVersion).toBeNull();
  expect(screen.getByRole("button", { name: "Accept ownership" })).toBeDisabled();
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("shipped transfer page does not mount or activate the dormant editor", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "transfer-a", horse_id: "horse-a", status: "pending_acceptance" }] } });
  render(<MemoryRouter initialEntries={["/horse-transfers"]}><HorseTransfers /></MemoryRouter>);
  await screen.findByTestId("horse-transfer-card-transfer-a");
  expect(useRegisteredEditor).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Accept ownership" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
