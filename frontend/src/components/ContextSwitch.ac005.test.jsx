// FF-01-R005 / FF-01-AC005, connected: "Morgan edits Cedar task; target Oak membership revoked before switch.
// Choose Save draft and switch to Oak. Cedar private draft preserved; Oak access denied; no Cedar data under
// Oak label and no submission."
//
// Real here: the profile menu's switch, the leave dialog (InputRecoveryProvider), activateBarnContext and the
// recovery seal, the active-barn store, the api client's request and response checks (including the revoked
// barn's 403), and an encrypted private draft (ProtectedDraftSession: write, mirror, seal, reopen, binding check).
// Stand-ins: the signed-in person (useAuth), the toast, the network (the recovery-draft server is an in-memory
// store scoped by the barn each request names, as the server scopes it) and the device journal (in memory instead
// of IndexedDB). A page reload can't run inside jsdom, so "after the reload" starts from the stored barn.
import React from "react";
import { webcrypto } from "crypto";
import { render, screen, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import ProfileMenu from "./ProfileMenu";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { activeBarn, api, sessionIdentity, tokens } from "../lib/api";
import { ProtectedDraftSession } from "../lib/protectedDraftJournal";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
// The first menu render pays the jsdom and Radix start-up cost.
jest.setTimeout(20000);

const originalCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
const originalLocation = window.location;
const originalAdapter = api.defaults.adapter;
beforeAll(() => {
  Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
  window.PointerEvent = MouseEvent;
  HTMLElement.prototype.hasPointerCapture = () => false;
  HTMLElement.prototype.setPointerCapture = () => {};
  HTMLElement.prototype.releasePointerCapture = () => {};
  HTMLElement.prototype.scrollIntoView = () => {};
});
afterAll(() => {
  if (originalCrypto) Object.defineProperty(globalThis, "crypto", originalCrypto); else delete globalThis.crypto;
  window.location = originalLocation;
});

const cedar = { barn_id: "cedar", role: "trainer", name: "Cedar Barn", home: true, active: true };
const oak = { barn_id: "oak", role: "trainer", name: "Oak Barn" };
const morgan = { id: "morgan", full_name: "Morgan Lee", role: "trainer", barn_id: "cedar", barn_name: "Cedar Barn", barns: [cedar, oak] };
const typed = "Left fore warm after work; recheck at 4";
const descriptor = { adapter: "care_task_editor", subject_id: "task-1", record_id: null, source_version: null };
const clone = (value) => JSON.parse(JSON.stringify(value));

// The recovery-draft server and this device's journal. The server keeps one draft per (person, barn, subject),
// bound to the barn the request names; the journal keeps encrypted records only.
function draftStore() {
  const records = new Map();
  const journal = {
    list: jest.fn(async (id) => [...records.values()].filter((r) => r.draft_id === id).map(clone)),
    put: jest.fn(async (record) => { records.set(record.id, clone(record)); return []; }),
    acknowledge: jest.fn(async (record) => { if (records.get(record.id)?.write_id !== record.write_id) return false; records.set(record.id, { ...clone(record), acknowledged: true }); return true; }),
    adopt: jest.fn(async (record, id) => { const next = { ...clone(record), id }; records.set(id, next); records.delete(record.id); return next; }),
    archive: jest.fn(), remove: jest.fn(async (id) => records.delete(id)), finish: jest.fn(), removeDraft: jest.fn(),
  };
  const drafts = {};
  const draft = (config) => {
    const barn = config?._expectedBarn;
    drafts[barn] = drafts[barn] || { revision: 0, snapshot: null,
      binding: { ...descriptor, draft_id: `draft-${barn}`, schema_version: 1, user_id: config?._expectedUser, barn_id: barn } };
    return drafts[barn];
  };
  const answer = (config) => { const d = draft(config); return { data: { draft_id: d.binding.draft_id, binding: clone(d.binding),
    key_b64: Buffer.alloc(32, 7).toString("base64"), revision: d.revision, snapshot: clone(d.snapshot) } }; };
  const remote = {
    post: jest.fn(async (path, _body, config) => (path === "/recovery-drafts/open" ? answer(config) : { data: {} })),
    get: jest.fn(async (_path, config) => answer(config)),
    put: jest.fn(async (_path, body, config) => {
      const d = draft(config);
      if (body.expected_revision !== d.revision) throw { response: { status: 409, data: { detail: { code: "recovery_conflict" } } } };
      d.revision += 1; d.snapshot = { revision: d.revision, nonce_b64: body.nonce_b64, ciphertext_b64: body.ciphertext_b64 };
      return { data: { revision: d.revision } };
    }),
    delete: jest.fn(),
  };
  return { records, journal, drafts, remote, session: () => new ProtectedDraftSession({ api: remote, journal }) };
}

let auth, store, cedarDraft, editor, sealed, unregisterSeal;
beforeEach(async () => {
  jest.clearAllMocks();
  localStorage.clear();
  activeBarn.set("cedar");
  window.matchMedia = jest.fn(() => ({ matches: false, addEventListener: jest.fn(), removeEventListener: jest.fn() }));
  auth = { user: morgan, logout: jest.fn(), refreshMe: jest.fn().mockResolvedValue(morgan) };
  useAuth.mockImplementation(() => auth);
  delete window.location;
  window.location = { assign: jest.fn(), reload: jest.fn(), pathname: "/today" };
  // Morgan's Cedar task note: a private draft opened for Morgan in Cedar, written through the real session.
  store = draftStore();
  cedarDraft = store.session();
  await cedarDraft.open(descriptor, "morgan", "cedar");
  editor = {
    label: "Cedar task", dirty: jest.fn(() => true),
    flush: jest.fn(async () => { await cedarDraft.write({ note: typed }); await cedarDraft.synchronize(); return true; }),
    submit: jest.fn().mockResolvedValue(true), discard: jest.fn().mockResolvedValue(true),
  };
  // The private-recovery participant: the real seal, recording which barn was active when it ran.
  sealed = [];
  unregisterSeal = registerRecoveryLifecycle({ seal: async () => { sealed.push(activeBarn.get()); return cedarDraft.seal(); } });
});
afterEach(() => {
  unregisterSeal();
  api.defaults.adapter = originalAdapter;
  tokens.clear(); sessionIdentity.set(null); localStorage.clear();
});

function CedarTaskEditor() {
  const recovery = useInputRecovery();
  React.useEffect(() => recovery.register("cedar-task", editor), [recovery]);
  return <textarea aria-label="Cedar task note" defaultValue={typed} />;
}

function mount() {
  render(<MemoryRouter initialEntries={["/today"]}><InputRecoveryProvider>
    <ProfileMenu /><CedarTaskEditor />
  </InputRecoveryProvider></MemoryRouter>);
}

async function chooseOak() {
  const interaction = userEvent.setup();
  await interaction.click(screen.getByRole("button", { name: "Open profile menu" }));
  act(() => screen.getByRole("menuitem", { name: "Switch role/facility" }).focus());
  await interaction.keyboard("{ArrowRight}");
  const choice = await screen.findByRole("menuitemradio", { name: "Oak Barn trainer" });
  act(() => choice.focus());
  await interaction.keyboard("{Enter}");
  return interaction;
}

// The app's own client, signed in as Morgan in whichever barn is stored, against a server that answers `reply`.
function signedInClient(reply) {
  const sent = [];
  tokens.set({ token: "access-morgan", refresh_token: "refresh-morgan" });
  sessionIdentity.set({ id: "morgan", barn_id: "cedar" });
  api.defaults.adapter = async (config) => {
    sent.push({ method: config.method, url: config.url, barn: config.headers["X-Active-Barn"] });
    return reply(config);
  };
  return sent;
}
const refusedAsNonMember = (config) => {
  const response = { status: 403, statusText: "Forbidden", data: { detail: "You are not a member of that barn" }, headers: {}, config };
  throw Object.assign(new Error("Request failed with status code 403"), { config, response, isAxiosError: true });
};

const nothingSaved = () => {
  expect(editor.flush).not.toHaveBeenCalled();
  expect(editor.submit).not.toHaveBeenCalled();
  expect(editor.discard).not.toHaveBeenCalled();
  expect(store.remote.put).not.toHaveBeenCalled();
  expect(screen.getByRole("textbox", { name: "Cedar task note" })).toHaveValue(typed);
};

test("AC005, revoked at the refresh: Oak is refused before anything is asked; the note stays as typed, nothing is saved or submitted, Cedar stays active", async () => {
  auth.refreshMe.mockResolvedValue({ ...morgan, barns: [cedar] });
  mount();
  await chooseOak();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "That workspace is no longer available. Your current workspace has not changed."));
  expect(auth.refreshMe).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  nothingSaved();
  expect(sealed).toEqual([]);
  expect(activeBarn.get()).toBe("cedar");
  expect(window.location.assign).not.toHaveBeenCalled();
  // The active context stays visible on the closed menu's trigger.
  expect(screen.getByRole("button", { name: "Open profile menu" })).toHaveTextContent("trainer · Cedar Barn");
});

test("AC005, revoked after the refresh: Save draft keeps a private Cedar draft, Oak is refused after the reload, nothing is submitted, and the note comes back in Cedar", async () => {
  // Oak is still listed when the menu refreshes; the membership ends before the reloaded app reaches the server.
  // Until the reload, any request through the app's own client is recorded (and answered with nothing).
  const appCalls = [];
  api.defaults.adapter = async (config) => { appCalls.push({ method: config.method, url: config.url }); return { status: 200, statusText: "OK", headers: {}, config, data: null }; };
  mount();
  const interaction = await chooseOak();
  const dialog = await screen.findByRole("alertdialog", { name: "Keep your input" });
  expect(dialog).toHaveTextContent("Cedar task has input to preserve. Saving a private draft does not submit or send anything.");
  expect([...dialog.querySelectorAll("button")].map((button) => button.textContent))
    .toEqual(["Save draft", "Submit changes", "Delete draft", "Stay"]);
  // Preserve by default: the first, focused choice is Save draft.
  expect(screen.getByRole("button", { name: "Save draft" })).toHaveFocus();
  expect(activeBarn.get()).toBe("cedar");
  expect(window.location.assign).not.toHaveBeenCalled();

  await interaction.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("/dashboard"));
  expect(editor.flush).toHaveBeenCalledTimes(1);
  expect(editor.submit).not.toHaveBeenCalled();
  expect(editor.discard).not.toHaveBeenCalled();
  // The draft was saved privately in Cedar: encrypted on this device and on the server, bound to Morgan and Cedar.
  expect(store.drafts.cedar.snapshot).not.toBeNull();
  expect(store.drafts.cedar.binding).toMatchObject({ user_id: "morgan", barn_id: "cedar" });
  expect(JSON.stringify([...store.records.values(), store.drafts.cedar])).not.toContain(typed);
  // The only network writes were the private draft's own; no task or other record was submitted,
  // and the app's own client sent nothing at all.
  expect(store.remote.put.mock.calls.map(([path, , config]) => [path, config._expectedBarn])).toEqual([[`/recovery-drafts/draft-cedar`, "cedar"]]);
  expect(store.remote.post.mock.calls.every(([path]) => path === "/recovery-drafts/open" || path.endsWith("/branches"))).toBe(true);
  expect(appCalls).toEqual([]);
  // Private recovery was sealed while Cedar was still active, before Oak was stored.
  expect(sealed).toEqual(["cedar"]);
  expect(cedarDraft.locked).toBe(true);
  expect(activeBarn.get()).toBe("oak");

  // The reload: the app starts in the stored barn, Oak, and the server no longer counts Morgan as a member.
  const sent = signedInClient(refusedAsNonMember);
  let shown;
  await api.get("/tasks").then((value) => { shown = value; }, () => {});
  expect(shown).toBeUndefined();
  expect(sent).toEqual([{ method: "get", url: "/tasks", barn: "oak" }]);
  expect(sealed).toEqual(["cedar", "oak"]);
  expect(activeBarn.get()).toBeNull();
  expect(window.location.reload).toHaveBeenCalledTimes(1);

  // Back in the home barn, Cedar: the same private draft opens with the note exactly as typed.
  const reopened = store.session();
  expect((await reopened.open(descriptor, "morgan", "cedar")).value).toEqual({ note: typed });
  await reopened.seal();
});

test.each([["Stay", (i) => i.click(screen.getByRole("button", { name: "Stay" }))], ["Escape", (i) => i.keyboard("{Escape}")]])(
  "AC005: %s keeps Cedar and the note as typed, with nothing saved, submitted or deleted", async (_name, leave) => {
    mount();
    const interaction = await chooseOak();
    await screen.findByRole("alertdialog", { name: "Keep your input" });
    await leave(interaction);
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    nothingSaved();
    expect(sealed).toEqual([]);
    expect(activeBarn.get()).toBe("cedar");
    expect(window.location.assign).not.toHaveBeenCalled();
  });

test("AC005: a Cedar answer that lands after Oak is stored is refused, so Cedar data never shows under Oak", async () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  let hold = false;
  const sent = signedInClient(async (config) => { if (hold) await held; return { status: 200, statusText: "OK", headers: {}, config, data: [{ id: "h1", name: "Cedar horse" }] }; });
  // The same request answered while Cedar is still active is accepted: only the barn change refuses it.
  await expect(api.get("/horses")).resolves.toMatchObject({ data: [{ name: "Cedar horse" }] });
  sent.length = 0; hold = true;
  const pending = api.get("/horses");
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0].barn).toBe("cedar");
  act(() => activeBarn.set("oak"));
  release();
  await expect(pending).rejects.toThrow("The response belongs to an earlier session or barn.");
});

describe("the Cedar draft cannot open under Oak", () => {
  test("AC005: a Cedar-bound draft handed to an Oak session is refused before any local copy is read or a key is kept", async () => {
    const remote = { post: jest.fn(async () => ({ data: { draft_id: "draft-cedar", binding: { ...descriptor, draft_id: "draft-cedar", schema_version: 1, user_id: "morgan", barn_id: "cedar" },
      key_b64: Buffer.alloc(32, 7).toString("base64"), revision: 0, snapshot: null } })), get: jest.fn(), put: jest.fn(), delete: jest.fn() };
    const journal = { list: jest.fn(async () => []) };
    const states = [];
    const session = new ProtectedDraftSession({ api: remote, journal, onState: (value) => states.push(value.status) });
    await expect(session.open(descriptor, "morgan", "oak")).rejects.toThrow("Recovery context was not confirmed.");
    expect(remote.post).toHaveBeenCalledWith("/recovery-drafts/open", descriptor, expect.objectContaining({ _expectedUser: "morgan", _expectedBarn: "oak" }));
    expect(journal.list).not.toHaveBeenCalled();
    expect(session.key).toBeNull();
    expect(states).not.toContain("ready");
  });
});
