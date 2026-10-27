// FF-39-R013 cases 4 and 7 (docs/EDITOR_RECOVERY_CASE_MATRIX.md), integrated:
// the real AuthProvider, InputRecoveryProvider, ProfileMenu, useProtectedDraft
// and protected draft journal (on the test IndexedDB), against a fake recovery
// server that, like the real one, scopes every draft to the signed-in account.
import React from "react";
import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { InputRecoveryProvider } from "../context/InputRecoveryContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { api, tokens, sessionIdentity } from "../lib/api";
import { recoveryIndexedDb } from "../testSupport/recoveryIndexedDb.test.fixture";
import ProfileMenu from "./ProfileMenu";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() },
  tokens: { getAccess: jest.fn(), getRefresh: jest.fn(), clear: jest.fn(), set: jest.fn() },
  activeBarn: { get: jest.fn(() => null), clear: jest.fn() },
  sessionIdentity: { get: jest.fn(), set: jest.fn() },
}));
jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../native/voiceSession", () => ({ startVoiceSessionSync: () => () => {} }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));

const USERS = {
  "token-a": { id: "actor-a", full_name: "First Author", role: "barn_owner", barn_id: "barn-a" },
  "token-b": { id: "actor-b", full_name: "Second Author", role: "barn_owner", barn_id: "barn-b" },
};
const copy = (value) => (value == null ? value : JSON.parse(JSON.stringify(value)));
let server, auth;

function recoveryServer() {
  const state = { token: null, drafts: new Map(), foreignAccess: [], recoveryBeforeIdentity: [], meResolved: false, me: null };
  const signedIn = () => USERS[state.token] || null;
  const owned = (path) => {
    const id = path.split("/")[2];
    const draft = [...state.drafts.values()].find((d) => d.id === id);
    if (!draft || draft.binding.user_id !== signedIn()?.id) {
      state.foreignAccess.push(path);
      throw { response: { status: 404, data: { detail: { code: "recovery_not_found" } } } };
    }
    return draft;
  };
  const response = (draft) => ({ data: { draft_id: draft.id, binding: copy(draft.binding), key_b64: draft.key,
    revision: draft.revision, snapshot: copy(draft.snapshot) } });
  const recovery = (path) => { if (!state.meResolved) state.recoveryBeforeIdentity.push(path); };
  api.post.mockImplementation(async (path, body, config) => {
    if (path === "/auth/logout") return { data: { ok: true } };
    if (path === "/auth/login") {
      const token = body.email === "a@example.test" ? "token-a" : "token-b";
      return { data: { user: USERS[token], token, refresh_token: `refresh-${token}` } };
    }
    recovery(path);
    if (path === "/recovery-drafts/open") {
      const user = signedIn();
      if (!user || config?._expectedUser !== user.id) throw { response: { status: 403 } };
      const scope = JSON.stringify([user.id, user.barn_id, body.adapter, body.subject_id, body.record_id, body.source_version]);
      if (!state.drafts.has(scope)) {
        const id = `draft-${state.drafts.size + 1}`;
        state.drafts.set(scope, { id, key: Buffer.alloc(32, state.drafts.size + 3).toString("base64"), revision: 0, snapshot: null,
          binding: { adapter: body.adapter, barn_id: user.barn_id, draft_id: id, record_id: body.record_id || null,
            schema_version: 1, source_version: body.source_version || null, subject_id: body.subject_id || null, user_id: user.id } });
      }
      return response(state.drafts.get(scope));
    }
    if (path === "/recovery-drafts/dispositions") return { data: { receipts: [] } };
    if (path.endsWith("/branches")) { owned(path); return { data: { recorded: true, branch_id: body.branch_id } }; }
    throw new Error(`unexpected POST ${path}`);
  });
  api.get.mockImplementation(async (path) => {
    if (path === "/auth/me") {
      const me = state.me ? await state.me : signedIn();
      state.meResolved = true;
      if (!me) throw { response: { status: 401 } };
      return { data: me };
    }
    recovery(path);
    if (path.endsWith("/branches")) { owned(path); return { data: { items: [], truncated: false, all_devices_accounted: false } }; }
    return response(owned(path));
  });
  api.put.mockImplementation(async (path, body) => {
    recovery(path);
    const draft = owned(path);
    if (body.expected_revision !== draft.revision) throw { response: { status: 409, data: { detail: { code: "recovery_conflict" } } } };
    draft.revision += 1;
    draft.snapshot = { revision: draft.revision, nonce_b64: body.nonce_b64, ciphertext_b64: body.ciphertext_b64 };
    return { data: { revision: draft.revision } };
  });
  tokens.getAccess.mockImplementation(() => state.token);
  tokens.getRefresh.mockImplementation(() => (state.token ? `refresh-${state.token}` : null));
  tokens.set.mockImplementation(({ token }) => { state.token = token; });
  tokens.clear.mockImplementation(() => { state.token = null; });
  return state;
}

function Editor() {
  const [value, setValue] = React.useState({ text: "" });
  const draft = useProtectedDraft({ adapter: "ai_intake", value, label: "Private note",
    onRestore: setValue, onLock: () => setValue({ text: "" }) });
  return <>
    <input aria-label="Private note" value={value.text} onChange={(e) => setValue({ text: e.target.value })} />
    <output data-testid="draft-ready">{String(draft.ready)}</output>
    <output data-testid="draft-status">{draft.status}</output>
  </>;
}
function Page() {
  auth = useAuth();
  if (auth.loading) return <p>Loading account</p>;
  if (!auth.user) return <h1>Sign in</h1>;
  return <><ProfileMenu /><Editor /></>;
}
const app = () => <MemoryRouter initialEntries={["/billing"]}><AuthProvider><InputRecoveryProvider><Page /></InputRecoveryProvider></AuthProvider></MemoryRouter>;

async function ready() {
  await waitFor(() => expect(screen.getByTestId("draft-ready")).toHaveTextContent("true"), WAIT);
}
async function typeAndMirror(text) {
  const before = server.drafts.size;
  await userEvent.setup().type(screen.getByRole("textbox", { name: "Private note" }), text);
  // "account": the latest edit is acknowledged by the account copy.
  await waitFor(() => expect(screen.getByTestId("draft-status")).toHaveTextContent("account"), WAIT);
  expect(server.drafts.size).toBe(before);
}
async function signOutSaving() {
  const interaction = userEvent.setup();
  await interaction.click(await screen.findByRole("button", { name: "Open profile menu" }));
  await interaction.click(screen.getByRole("menuitem", { name: "Sign out" }));
  const dialog = screen.queryByRole("alertdialog");
  if (dialog) await interaction.click(screen.getByRole("button", { name: "Save draft", exact: true }));
  expect(await screen.findByRole("heading", { name: "Sign in" }, WAIT)).toBeVisible();
}
// Generous waits: the real journal encrypts and commits per keystroke, which
// is slow on a loaded CI runner.
const WAIT = { timeout: 5000 };
const signIn = (email) => act(async () => { await auth.login(email, "synthetic-password"); });

beforeAll(() => {
  Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
  globalThis.TextEncoder = TextEncoder; globalThis.TextDecoder = TextDecoder;
  window.PointerEvent = MouseEvent;
  HTMLElement.prototype.hasPointerCapture = () => false;
  HTMLElement.prototype.setPointerCapture = () => {};
  HTMLElement.prototype.releasePointerCapture = () => {};
  HTMLElement.prototype.scrollIntoView = () => {};
});
beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  Object.defineProperty(globalThis, "indexedDB", { value: recoveryIndexedDb(), configurable: true });
  window.matchMedia = jest.fn(() => ({ matches: false, addEventListener: jest.fn(), removeEventListener: jest.fn() }));
  server = recoveryServer();
  sessionIdentity.get.mockImplementation(() => null);
});

test("case 4: A signs out, B signs in and sees nothing of A's, then A signs in again and gets the draft back", async () => {
  server.token = "token-a";
  render(app());
  await ready();
  await typeAndMirror("A private 1.");
  await signOutSaving();

  await signIn("b@example.test");
  await ready();
  expect(screen.getByRole("textbox", { name: "Private note" })).toHaveValue("");
  expect(screen.queryByDisplayValue(/A private/)).not.toBeInTheDocument();
  expect(server.drafts.size).toBe(2);                     // B opened its own scope, not A's
  await signOutSaving();

  await signIn("a@example.test");
  await ready();
  expect(await screen.findByDisplayValue("A private 1.", {}, WAIT)).toBeInTheDocument();
  expect(server.drafts.size).toBe(2);                     // A's original draft, not a new one
  expect(server.foreignAccess).toEqual([]);               // no request ever reached another account's draft
});

test("case 4 after remount: a cold start as B shows nothing of A's, and a cold start as A restores it", async () => {
  server.token = "token-a";
  const first = render(app());
  await ready();
  await typeAndMirror("A unfinished 2,");
  first.unmount();

  server.token = "token-b";
  const second = render(app());
  await ready();
  expect(screen.getByRole("textbox", { name: "Private note" })).toHaveValue("");
  second.unmount();

  server.token = "token-a";
  render(app());
  expect(await screen.findByDisplayValue("A unfinished 2,", {}, WAIT)).toBeInTheDocument();
  expect(server.foreignAccess).toEqual([]);
});

test("case 7: a cold start opens no draft and shows no editor until /auth/me confirms the account", async () => {
  server.token = "token-a";
  const first = render(app());
  await ready();
  await typeAndMirror("Before reload");
  first.unmount();
  // A new document with the stored token: identity is slow to confirm.
  let confirm;
  server.me = new Promise((resolve) => { confirm = resolve; });
  server.meResolved = false;
  render(app());
  await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
  expect(screen.getByText("Loading account")).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Private note" })).not.toBeInTheDocument();
  expect(server.recoveryBeforeIdentity).toEqual([]);
  await act(async () => { confirm(USERS["token-a"]); });
  expect(await screen.findByDisplayValue("Before reload", {}, WAIT)).toBeInTheDocument();
  expect(server.recoveryBeforeIdentity).toEqual([]);
});

test("case 7: when /auth/me names another account than the one stored, only that account's scope opens", async () => {
  server.token = "token-a";
  const first = render(app());
  await ready();
  await typeAndMirror("Only for A");
  first.unmount();
  // The stored session still says A, but the token now belongs to B.
  sessionIdentity.get.mockImplementation(() => ({ userId: "actor-a" }));
  server.token = "token-b";
  render(app());
  await ready();
  expect(screen.getByRole("textbox", { name: "Private note" })).toHaveValue("");
  expect(screen.queryByDisplayValue("Only for A")).not.toBeInTheDocument();
  const opens = api.post.mock.calls.filter(([path]) => path === "/recovery-drafts/open");
  expect(opens.at(-1)[2]._expectedUser).toBe("actor-b");
  expect(server.foreignAccess).toEqual([]);
});

test("case 7: a failed /auth/me opens no draft at all and shows sign-in", async () => {
  server.token = "token-a";
  server.me = Promise.resolve(null);                      // the stored token no longer works
  render(app());
  expect(await screen.findByRole("heading", { name: "Sign in" }, WAIT)).toBeVisible();
  expect(tokens.clear).toHaveBeenCalled();
  expect(api.post.mock.calls.filter(([path]) => path.startsWith("/recovery-drafts"))).toEqual([]);
  expect(api.get.mock.calls.filter(([path]) => path.startsWith("/recovery-drafts"))).toEqual([]);
});
