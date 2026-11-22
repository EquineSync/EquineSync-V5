// FF-01-R005 / FF-01-AC005, connected: "Morgan edits Cedar task; target Oak membership revoked before switch.
// Choose Save draft and switch to Oak. Cedar private draft preserved; Oak access denied; no Cedar data under
// Oak label and no submission."
//
// The pieces run for real here: the profile menu's switch, the leave dialog (InputRecoveryProvider),
// activateBarnContext and the recovery seal, the active-barn store, the api client's refusal handling and the
// private-draft binding check. Only the signed-in person (useAuth), the toast and the network are stand-ins.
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

Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
// The first menu render pays the jsdom and Radix start-up cost.
jest.setTimeout(20000);

const cedar = { barn_id: "cedar", role: "trainer", name: "Cedar Barn", home: true, active: true };
const oak = { barn_id: "oak", role: "trainer", name: "Oak Barn" };
const morgan = { id: "morgan", full_name: "Morgan Lee", role: "trainer", barn_id: "cedar", barn_name: "Cedar Barn", barns: [cedar, oak] };
const typed = "Left fore warm after work; recheck at 4";

let auth, editor, sealed;

beforeAll(() => {
  window.PointerEvent = MouseEvent;
  HTMLElement.prototype.hasPointerCapture = () => false;
  HTMLElement.prototype.setPointerCapture = () => {};
  HTMLElement.prototype.releasePointerCapture = () => {};
  HTMLElement.prototype.scrollIntoView = () => {};
});

let unregisterSeal = () => {};
beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  activeBarn.set("cedar");
  window.matchMedia = jest.fn(() => ({ matches: false, addEventListener: jest.fn(), removeEventListener: jest.fn() }));
  auth = { user: morgan, logout: jest.fn(), refreshMe: jest.fn().mockResolvedValue(morgan) };
  useAuth.mockImplementation(() => auth);
  delete window.location;
  window.location = { assign: jest.fn(), reload: jest.fn(), pathname: "/today" };
  editor = {
    label: "Cedar task", dirty: jest.fn(() => true),
    flush: jest.fn().mockResolvedValue(true), submit: jest.fn().mockResolvedValue(true), discard: jest.fn().mockResolvedValue(true),
  };
  // The private-recovery participant: records which barn was active when the seal ran.
  sealed = [];
  unregisterSeal = registerRecoveryLifecycle({ seal: jest.fn(async () => { sealed.push(activeBarn.get()); return true; }) });
});
afterEach(() => unregisterSeal());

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

const untouched = () => {
  expect(editor.flush).not.toHaveBeenCalled();
  expect(editor.submit).not.toHaveBeenCalled();
  expect(editor.discard).not.toHaveBeenCalled();
  expect(screen.getByRole("textbox", { name: "Cedar task note" })).toHaveValue(typed);
};

test("AC005: Oak revoked before the switch: Oak is refused, the Cedar draft stays, nothing is submitted and Cedar stays active", async () => {
  auth.refreshMe.mockResolvedValue({ ...morgan, barns: [cedar] });
  mount();
  await chooseOak();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "That workspace is no longer available. Your current workspace has not changed."));
  expect(auth.refreshMe).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  untouched();
  expect(sealed).toEqual([]);
  expect(activeBarn.get()).toBe("cedar");
  expect(window.location.assign).not.toHaveBeenCalled();
  // The active context stays visible on the closed menu's trigger.
  expect(screen.getByRole("button", { name: "Open profile menu" })).toHaveTextContent("trainer · Cedar Barn");
});

test("AC005: an allowed switch with a Cedar draft open asks first; Save draft saves it, submits nothing, seals, then reloads into Oak", async () => {
  mount();
  const interaction = await chooseOak();
  const dialog = await screen.findByRole("alertdialog", { name: "Keep your input" });
  expect(dialog).toHaveTextContent("Cedar task has input to preserve. Saving a private draft does not submit or send anything.");
  const choices = [...dialog.querySelectorAll("button")].map((button) => button.textContent);
  expect(choices).toEqual(["Save draft", "Submit changes", "Delete draft", "Stay"]);
  expect(screen.getByRole("button", { name: "Save draft" })).toHaveFocus();
  // Nothing changes while the choice is open.
  expect(activeBarn.get()).toBe("cedar");
  expect(window.location.assign).not.toHaveBeenCalled();

  await interaction.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("/dashboard"));
  expect(editor.flush).toHaveBeenCalledTimes(1);
  expect(editor.submit).not.toHaveBeenCalled();
  expect(editor.discard).not.toHaveBeenCalled();
  // Private recovery is sealed while Cedar is still the active barn, before Oak is stored.
  expect(sealed).toEqual(["cedar"]);
  expect(activeBarn.get()).toBe("oak");
  expect(auth.refreshMe).toHaveBeenCalledTimes(1);
});

test.each([["Stay", (i) => i.click(screen.getByRole("button", { name: "Stay" }))], ["Escape", (i) => i.keyboard("{Escape}")]])(
  "AC005: %s keeps Cedar and the draft as typed, with nothing saved, submitted or deleted", async (_name, leave) => {
    mount();
    const interaction = await chooseOak();
    await screen.findByRole("alertdialog", { name: "Keep your input" });
    await leave(interaction);
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    untouched();
    expect(sealed).toEqual([]);
    expect(activeBarn.get()).toBe("cedar");
    expect(window.location.assign).not.toHaveBeenCalled();
  });

describe("after the reload, Oak's membership is gone", () => {
  let sent;
  beforeEach(() => {
    sent = [];
    tokens.set({ token: "access-morgan", refresh_token: "refresh-morgan" });
    activeBarn.set("oak");
    sessionIdentity.set({ id: "morgan", barn_id: "cedar" });
    api.defaults.adapter = async (config) => {
      sent.push({ url: config.url, barn: config.headers["X-Active-Barn"] });
      const response = { status: 403, statusText: "Forbidden", data: { detail: "You are not a member of that barn" }, headers: {}, config };
      throw Object.assign(new Error("Request failed with status code 403"), { config, response, isAxiosError: true });
    };
  });
  afterEach(() => { delete api.defaults.adapter; tokens.clear(); sessionIdentity.set(null); });

  test("AC005: the server's refusal seals private recovery, drops Oak and reloads into the home barn; no data is handed over", async () => {
    let result;
    await api.get("/dashboard/summary").then((value) => { result = value; }, () => {});
    expect(result).toBeUndefined();
    expect(sent).toEqual([{ url: "/dashboard/summary", barn: "oak" }]);
    expect(sealed).toEqual(["oak"]);
    expect(activeBarn.get()).toBeNull();
    expect(window.location.reload).toHaveBeenCalledTimes(1);
  });
});

describe("the Cedar draft cannot open under Oak", () => {
  const descriptor = { adapter: "care_task_editor", subject_id: "task-1", record_id: null, source_version: null };
  const cedarBinding = { ...descriptor, draft_id: "draft-cedar", schema_version: 1, user_id: "morgan", barn_id: "cedar" };
  const draftApi = () => ({
    post: jest.fn(async () => ({ data: { draft_id: "draft-cedar", binding: { ...cedarBinding }, key_b64: Buffer.alloc(32, 7).toString("base64"), revision: 0, snapshot: null } })),
    get: jest.fn(), put: jest.fn(), delete: jest.fn(),
  });
  const journal = () => ({ list: jest.fn(async () => []), put: jest.fn(), acknowledge: jest.fn(), adopt: jest.fn(), archive: jest.fn(), remove: jest.fn(), finish: jest.fn(), removeDraft: jest.fn() });

  test("AC005: a Cedar-bound private draft is refused when the session expects Oak, before any local copy is read", async () => {
    const remote = draftApi(); const local = journal(); const states = [];
    const session = new ProtectedDraftSession({ api: remote, journal: local, onState: (value) => states.push(value.status) });
    await expect(session.open(descriptor, "morgan", "oak")).rejects.toThrow("Recovery context was not confirmed.");
    expect(remote.post).toHaveBeenCalledWith("/recovery-drafts/open", descriptor, expect.objectContaining({ _expectedUser: "morgan", _expectedBarn: "oak" }));
    expect(local.list).not.toHaveBeenCalled();
    expect(session.key).toBeNull();
    expect(states).not.toContain("ready");
  });

  test("the same draft opens in Cedar, its own barn", async () => {
    const remote = draftApi(); const local = journal();
    const session = new ProtectedDraftSession({ api: remote, journal: local });
    await session.open(descriptor, "morgan", "cedar");
    expect(local.list).toHaveBeenCalledWith("draft-cedar");
    expect(session.binding).toEqual(cedarBinding);
    await session.seal();
  });
});
