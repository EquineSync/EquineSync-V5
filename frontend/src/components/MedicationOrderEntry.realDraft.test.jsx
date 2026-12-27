// The lead on #2056 (7752235138): "Stopped waiting" was true on this device only, and the form's tests all replaced
// useProtectedDraft, which is why it didn't show. Here the real useProtectedDraft, InputRecoveryProvider and protected
// draft journal (on the test IndexedDB) run against a fake recovery server that keeps every account snapshot, so a test
// can read what another device would restore.
import React from "react";
import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { InputRecoveryProvider } from "../context/InputRecoveryContext";
import MedicationOrderEntry, { ORDER_ENTRY } from "./MedicationOrderEntry";
import { api } from "../lib/api";
import { decryptDraft, importDraftKey } from "../lib/protectedDraftJournal";
import { recoveryIndexedDb } from "../testSupport/recoveryIndexedDb.test.fixture";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() },
  activeBarn: { get: jest.fn(() => null) },
}));
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn-a" } }),
}));

const PATTERN = "^\\s*\\d+(?:\\.\\d+)?\\s*(?:mg|g|ml|tab|tabs)\\s*$";
const OPS = { can_order: true, operations: true, required: ["name", "dosage", "frequency"], dosage_pattern: PATTERN };
const STOPPED = "Stopped waiting for that save. It may already have been made: check the medication list before entering it again.";
const ACCOUNT = "Your account couldn't be updated, so another device may still offer this save.";
const offline = () => Object.assign(new Error("Network Error"), { response: undefined });
const copy = (value) => (value == null ? value : JSON.parse(JSON.stringify(value)));
const WAIT = { timeout: 5000 };
jest.setTimeout(30000);

// The account side of private drafts: one draft per person and subject, each PUT kept, so the tests can read every
// snapshot the account held. ``offline`` makes the account unreachable, as a lost connection would.
let server;
function recoveryServer() {
  const state = { draft: null, history: [], offline: false, putsLeft: Infinity };
  const response = () => ({ data: { draft_id: state.draft.id, binding: copy(state.draft.binding), key_b64: state.draft.key,
    revision: state.draft.revision, snapshot: copy(state.draft.snapshot) } });
  const reach = () => { if (state.offline) throw offline(); };
  api.get.mockImplementation(async (path) => {
    if (path === ORDER_ENTRY) return { data: OPS };
    reach();
    if (path.endsWith("/branches")) return { data: { items: [], truncated: false, all_devices_accounted: false } };
    if (path.startsWith("/recovery-drafts/")) return response();
    throw new Error(`unexpected GET ${path}`);
  });
  api.post.mockImplementation(async (path, body) => {
    if (path === "/medications") throw offline();   // the save's answer is lost: its outcome isn't known
    reach();
    if (path === "/recovery-drafts/open") {
      if (!state.draft) {
        state.draft = { id: "draft-1", key: Buffer.alloc(32, 7).toString("base64"), revision: 0, snapshot: null,
          binding: { adapter: body.adapter, barn_id: "barn-a", draft_id: "draft-1", record_id: body.record_id || null,
            schema_version: 1, source_version: body.source_version || null, subject_id: body.subject_id || null, user_id: "manager" } };
      }
      return response();
    }
    if (path === "/recovery-drafts/dispositions") return { data: { receipts: [] } };
    if (path.endsWith("/branches")) return { data: { recorded: true, branch_id: body.branch_id } };
    throw new Error(`unexpected POST ${path}`);
  });
  api.put.mockImplementation(async (path, body) => {
    reach();
    if (state.putsLeft <= 0) throw offline();   // the connection drops after the writes still allowed
    state.putsLeft -= 1;
    if (body.expected_revision !== state.draft.revision) throw { response: { status: 409, data: { detail: { code: "recovery_conflict" } } } };
    state.draft.revision += 1;
    state.draft.write_id = body.write_id;
    state.draft.snapshot = { revision: state.draft.revision, nonce_b64: body.nonce_b64, ciphertext_b64: body.ciphertext_b64 };
    state.history.push(copy(state.draft.snapshot));
    return { data: { revision: state.draft.revision } };
  });
  return state;
}
// What the account held, in order, as another device would read each snapshot.
const accountSnapshots = async () => {
  const key = await importDraftKey(server.draft.key);
  return Promise.all(server.history.map((snapshot) => decryptDraft(key, server.draft.binding, snapshot)));
};

beforeAll(() => {
  Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
  globalThis.TextEncoder = TextEncoder; globalThis.TextDecoder = TextDecoder;
});
beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  window.history.replaceState({}, "", "/");
  globalThis.indexedDB = recoveryIndexedDb();
  server = recoveryServer();
});

const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = async (name) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });

// A save whose answer was lost: kept on the account with its request id, then waiting.
async function unconfirmedSave() {
  render(<MemoryRouter><InputRecoveryProvider>
    <MedicationOrderEntry horseId="h-1" requestConfig={{}} onCreated={jest.fn()} />
  </InputRecoveryProvider></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "New medication order" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save order" })).toBeDisabled(), WAIT);
  type("Medicine", "Bute"); type("Dose", "1 g"); type("How often", "daily");
  await waitFor(() => expect(screen.getByRole("button", { name: "Save order" })).toBeEnabled(), WAIT);
  await click("Save order");
  await screen.findByRole("button", { name: "Stop waiting for this save" }, WAIT);
  const held = (await accountSnapshots()).filter((value) => value?.submission?.state === "unknown");
  expect(held.length).toBeGreaterThan(0);   // another device would offer this save
  return held[held.length - 1].submission;
}

test("stopping waiting leaves the account holding no pending save, so another device no longer offers it", async () => {
  const pending = await unconfirmedSave();
  await click("Stop waiting for this save");
  await click("Stop waiting");
  await screen.findByRole("button", { name: "New medication order" }, WAIT);
  expect(screen.getByText(STOPPED)).toBeInTheDocument();
  expect(screen.queryByText(ACCOUNT)).toBeNull();
  const snapshots = await accountSnapshots();
  const last = snapshots.map((value) => value?.submission?.request_id || null).lastIndexOf(pending.request_id);
  const after = snapshots.slice(last + 1);
  // The account kept the draft without its save, and without the order's words, before this device cleared it.
  expect(after.some((value) => value && "form" in value && value.submission === null)).toBe(true);
  expect(after.every((value) => !value?.submission && !value?.form?.name)).toBe(true);
  expect(api.post.mock.calls.filter(([path]) => path === "/medications")).toHaveLength(1);
});

test("stopping waiting while the account can't be reached still closes the form, and says another device may offer the save", async () => {
  await unconfirmedSave();
  server.offline = true;
  await click("Stop waiting for this save");
  await click("Stop waiting");
  await screen.findByRole("button", { name: "New medication order" }, WAIT);
  expect(screen.getByRole("status")).toHaveTextContent(`${STOPPED} ${ACCOUNT}`);
  expect(screen.queryByTestId("med-order-form")).toBeNull();
  const snapshots = await accountSnapshots();
  expect(snapshots[snapshots.length - 1]?.submission?.state).toBe("unknown");   // why the person is told so
  expect(api.post.mock.calls.filter(([path]) => path === "/medications")).toHaveLength(1);
});

// The independent review of the follow-up: the account's copy is kept, then the connection drops before this device's
// completion reaches the account. Another device restores what the account holds: nothing it could save again.
test("a connection lost after the account's copy is kept leaves the account nothing that could be saved again", async () => {
  await unconfirmedSave();
  server.putsLeft = 1;   // the account's copy, then nothing more
  await click("Stop waiting for this save");
  await click("Stop waiting");
  await screen.findByRole("button", { name: "New medication order" }, WAIT);
  expect(screen.getByRole("status")).toHaveTextContent(STOPPED);
  const snapshots = await accountSnapshots();
  const last = snapshots[snapshots.length - 1];
  expect(last).toEqual({ form: { name: "", dosage: "", frequency: "", route: "", times: [] }, submission: null });
});
