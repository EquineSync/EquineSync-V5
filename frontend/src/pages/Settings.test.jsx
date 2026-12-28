import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import Settings from "./Settings";
import PrivateDrafts from "./PrivateDrafts";
import { activeBarn, api } from "../lib/api";
import { decryptDraft, encryptDraft, importDraftKey } from "../lib/protectedDraftJournal";
import { SETUP_ROUTE } from "../lib/roleLanding";
import { getRoleNavigation } from "../lib/roleNavigation";

let mockUser;
let mockRealRecovery = false;
let mockDraftJournal;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn(), logout: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn().mockResolvedValue({ data: {} }), post: jest.fn(), put: jest.fn() } }));
jest.mock("../components/QuietHoursCard", () => ({ __esModule: true, default: () => <div data-testid="barn-clock-card" /> }));
jest.mock("../components/NotificationDeliveriesCard", () => ({ __esModule: true, default: () => <div data-testid="notice-outcomes-card" /> }));
jest.mock("../components/DelegationCard", () => ({ __esModule: true, default: ({ offersOnly }) => <div data-testid="delegation-card-mock" data-offers-only={offersOnly ? "yes" : "no"} /> }));
jest.mock("../components/BarnGrantsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/TrainingProgramRunnersCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/HorseSharingCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/BarnJoinRequestsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/GuardianAuthorityPanel", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/NotificationPrefsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/MyQuietHoursCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/OwnerUpdateEmailCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/SmsProofCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/PushProofCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/PhoneNotificationsCard", () => ({ __esModule: true, default: () => <div data-testid="phone-notifications-card-mock" /> }));
jest.mock("../components/PrivateCustodyControls", () => ({ __esModule: true, default: () => null }));
jest.mock("../hooks/useProtectedDraft", () => options => mockRealRecovery
  ? jest.requireActual("../hooks/useProtectedDraft").default(options) : ({
  ready: true,
  preserve: jest.fn(async () => true),
  complete: jest.fn(async () => true),
  guardLeave: action => action(),
}));
jest.mock("../lib/protectedDraftJournal", () => {
  const actual = jest.requireActual("../lib/protectedDraftJournal");
  return {
    ...actual,
    createDraftJournal: (...args) => mockDraftJournal ?? actual.createDraftJournal(...args),
    ProtectedDraftSession: class extends actual.ProtectedDraftSession {
      constructor(options) { super({ ...options, journal: mockDraftJournal }); }
    },
  };
});

beforeEach(() => {
  api.get.mockReset().mockResolvedValue({ data: {} });
  api.post.mockReset();
  api.put.mockReset();
});

const managerContext = { data: {
  active_context: { account_type: "facility", membership_status: "active", role: "barn_manager" },
} };

test.each([["admin", "barn", true], ["barn_owner", "barn", true], ["barn_manager", "barn", true], ["trainer", "barn", false], ["parent", "barn", false],
  ["barn_owner", "acct_owner_1", false], ["barn_manager", "acct_owner_1", false]])("the barn clock card for %s on %s: %p", async (role, barn_id, shown) => {
    mockUser = { id: "u", barn_id, role };
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    expect(screen.queryAllByTestId("barn-clock-card")).toHaveLength(shown ? 1 : 0);
  });

// FF-04-R004 PR 2: the five roles that had the card keep it as it was; everyone else may be offered a delegation (a
// barn owner is in the card's "To" list), so they get the card in its offers-only form, which shows only while offers
// are on and they have one.
// FF-29-R004 / R011 (B30): the barn's notice outcomes sit under the barn clock, for barn management only (barn:manage);
// the card itself shows nothing until its read answers, so with the switch off nothing new appears.
test.each([["admin", "barn", true], ["barn_owner", "barn", true], ["barn_manager", "barn", true], ["trainer", "barn", false],
  ["groom", "barn", false], ["horse_owner", "barn", false], ["veterinarian", "barn", false], ["farrier", "barn", false],
  ["parent", "barn", false], ["rider", "barn", false], ["barn_owner", "acct_owner_1", false]])("the notice outcomes entry for %s on %s: %p", async (role, barn_id, shown) => {
    mockUser = { id: "u", barn_id, role };
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    expect(screen.queryAllByTestId("notice-outcomes-card")).toHaveLength(shown ? 1 : 0);
  });

test.each([["admin", "no"], ["barn_manager", "no"], ["trainer", "no"], ["groom", "no"], ["working_student", "no"],
  ["barn_owner", "yes"], ["horse_owner", "yes"], ["rider", "yes"], ["parent", "yes"]])("the delegation card for %s, offers only: %s", async (role, offersOnly) => {
    mockUser = { id: "u", barn_id: "barn", role };
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    const cards = screen.getAllByTestId("delegation-card-mock");
    expect(cards).toHaveLength(1);
    expect(cards[0]).toHaveAttribute("data-offers-only", offersOnly);
  });

// FF-01-R008 clause 1: the card shows where the menu shows Setup: a setup role in this barn (admin, barn_owner and
// barn_manager, the roles GET /onboarding/readiness and POST /onboarding/reset admit: BN16B_SETUP_ACCESS_ROLES in
// routes/onboarding.py), and not a platform account with no barn chosen, whose menu is the platform one. Every other
// role that may open Settings (accountSettings in App.js) gets no card.
const SETTINGS_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent",
  "rider", "service_provider", "veterinarian", "farrier"];
const SETUP_ROLES = ["admin", "barn_owner", "barn_manager"];

test.each(SETTINGS_ROLES.map(role => [role, SETUP_ROLES.includes(role)]))("the Re-Open Setup card for %s: %p", async (role, shown) => {
  mockUser = { id: "u", barn_id: "barn", role };
  await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
  expect(screen.queryAllByTestId("reopen-setup")).toHaveLength(shown ? 1 : 0);
  expect(screen.queryAllByRole("heading", { name: "Re-Open Barn Setup Wizard" })).toHaveLength(shown ? 1 : 0);
});

test("a platform account working in a barn where it holds a setup role gets the Re-Open Setup card", async () => {
  mockUser = { id: "u", barn_id: "barn", role: "admin", platform_role: "super_admin" };
  const active = jest.spyOn(activeBarn, "get").mockReturnValue("barn");
  try {
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    expect(screen.getByTestId("reopen-setup")).toBeInTheDocument();
  } finally {
    active.mockRestore();
  }
});

test("a platform account with no barn chosen gets no Re-Open Setup card", async () => {
  mockUser = { id: "u", barn_id: "barn", role: "admin", platform_role: "super_admin" };
  const active = jest.spyOn(activeBarn, "get").mockReturnValue(null);
  try {
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    expect(screen.queryByTestId("reopen-setup")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Re-Open Barn Setup Wizard" })).toBeNull();
  } finally {
    active.mockRestore();
  }
});

// One rule for the card and the menu: for every role that may open Settings, the card shows exactly where
// getRoleNavigation offers the setup route, so the two cannot drift apart.
test.each([["a barn member", undefined, null, SETUP_ROLES], ["a platform account in a chosen barn", "super_admin", "barn", SETUP_ROLES],
  ["a platform account with no barn chosen", "super_admin", null, []]])("the Re-Open Setup card shows where the menu shows Setup, for %s",
  async (_who, platformRole, chosenBarn, expected) => {
    const active = jest.spyOn(activeBarn, "get").mockReturnValue(chosenBarn);
    try {
      const rows = [];
      for (const role of SETTINGS_ROLES) {
        mockUser = { id: "u", barn_id: "barn", role, ...(platformRole ? { platform_role: platformRole } : {}) };
        let view;
        await act(async () => { view = render(<MemoryRouter><Settings /></MemoryRouter>); });
        const card = screen.queryAllByTestId("reopen-setup").length === 1;
        const menu = getRoleNavigation(mockUser).some(section => section.items.some(entry => entry.to === SETUP_ROUTE));
        rows.push({ role, card, menu });
        view.unmount();
      }
      expect(rows.filter(row => row.card !== row.menu)).toEqual([]);
      expect(rows.filter(row => row.card).map(row => row.role)).toEqual(expected);
    } finally {
      active.mockRestore();
    }
  });

test("a barn manager's Re-Open Setup resets setup and opens the setup route", async () => {
  mockUser = { id: "u", barn_id: "barn", role: "barn_manager" };
  api.post.mockResolvedValue({ data: { ok: true } });
  await act(async () => {
    render(<MemoryRouter initialEntries={["/settings"]}><Routes>
      <Route path="/settings" element={<Settings />} />
      <Route path={SETUP_ROUTE} element={<div data-testid="setup-page" />} />
    </Routes></MemoryRouter>);
  });
  await act(async () => { fireEvent.click(screen.getByTestId("reopen-setup")); });
  expect(api.post).toHaveBeenCalledWith("/onboarding/reset");
  expect(await screen.findByTestId("setup-page")).toBeInTheDocument();
});

test("Settings leads to Your Data and Delete Account by the names the Privacy Policy gives", async () => {
  mockUser = { id: "u", barn_id: "barn", role: "horse_owner" };
  await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
  expect(screen.getByRole("heading", { name: "Your Data" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Download Your Data" })).toHaveAttribute("href", "/settings/your-data");
  expect(screen.getByRole("link", { name: "Delete Account" })).toHaveAttribute("href", "/settings/your-data");
});

test("a barn manager saves and reloads the paperwork renewal interval from Settings", async () => {
  mockUser = { id: "manager", barn_id: "barn", role: "barn_manager" };
  let storedDays = 365;
  let version = 1;
  api.get.mockImplementation(async url => {
    if (url === "/account/context") {
      return { data: { active_context: { account_type: "facility", membership_status: "active", role: "barn_manager" } } };
    }
    if (url === "/barn") return { data: { id: "barn", paperwork_renewal_enabled: true, paperwork_renewal_days: storedDays } };
    if (url === "/editor-sources/paperwork_renewal") return { data: { source_version: `policy-${version}` } };
    return { data: {} };
  });
  api.post.mockImplementation(async (url, body) => {
    expect(url).toBe("/editor-commands/paperwork_renewal/save");
    storedDays = body.data.paperwork_renewal_days;
    version += 1;
    return { data: {
      request_id: body.request_id, adapter: "paperwork_renewal", action: "save",
      state: "completed", result: { ok: true, status: "saved" },
    } };
  });

  const openSettings = () => render(<MemoryRouter><Settings /></MemoryRouter>);
  const saveInterval = async (days, sourceVersion, call) => {
    const input = await screen.findByRole("spinbutton", { name: "Paperwork renewal days" });
    const save = screen.getByRole("button", { name: "Save Paperwork Renewal" });
    fireEvent.change(input, { target: { value: String(days) } });
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenNthCalledWith(
      call,
      "/editor-commands/paperwork_renewal/save",
      expect.objectContaining({
        base_version: sourceVersion,
        context: expect.objectContaining({ subject_id: "barn" }),
        data: { paperwork_renewal_days: days },
      }),
      expect.objectContaining({ _expectedUser: "manager", _expectedBarn: "barn" }),
    ));
  };

  const original = openSettings();
  expect(await screen.findByRole("spinbutton", { name: "Paperwork renewal days" })).toHaveValue(365);
  await saveInterval(730, "policy-1", 1);
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/barn")).toHaveLength(2));
  original.unmount();

  const reloaded = openSettings();
  expect(await screen.findByRole("spinbutton", { name: "Paperwork renewal days" })).toHaveValue(730);
  await saveInterval(365, "policy-2", 2);
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/barn")).toHaveLength(4));
  reloaded.unmount();
  openSettings();
  expect(await screen.findByRole("spinbutton", { name: "Paperwork renewal days" })).toHaveValue(365);
  expect(api.put).not.toHaveBeenCalled();
});

test("a barn manager can save 730 again after a yearly reset without reopening Settings", async () => {
  mockUser = { id: "manager", barn_id: "barn", role: "barn_manager" };
  let storedDays = 365;
  const receipts = new Map();
  const reads = [];
  const writes = [];
  const sourceVersion = () => `revision-${writes.length}-for-${storedDays}`;
  api.get.mockImplementation(async url => {
    if (url === "/account/context") return managerContext;
    if (url === "/barn") {
      reads.push(storedDays);
      return { data: { id: "barn", paperwork_renewal_enabled: true, paperwork_renewal_stored: true, paperwork_renewal_days: storedDays } };
    }
    if (url === "/editor-sources/paperwork_renewal") return { data: { source_version: sourceVersion() } };
    return { data: {} };
  });
  api.post.mockImplementation(async (url, body) => {
    expect(url).toBe("/editor-commands/paperwork_renewal/save");
    if (receipts.has(body.request_id)) return receipts.get(body.request_id);
    expect(body.base_version).toBe(sourceVersion());
    storedDays = body.data.paperwork_renewal_days;
    writes.push(storedDays);
    const response = { data: {
      request_id: body.request_id, adapter: "paperwork_renewal", action: "save",
      state: "completed", result: { ok: true, status: "saved", source_version: sourceVersion() },
    } };
    receipts.set(body.request_id, response);
    return response;
  });

  render(<MemoryRouter><Settings /></MemoryRouter>);
  const input = await screen.findByRole("spinbutton", { name: "Paperwork renewal days" });
  expect(input).toHaveValue(365);
  const choices = [730, 365, 730];
  for (const [index, days] of choices.entries()) {
    fireEvent.change(input, { target: { value: String(days) } });
    const save = await screen.findByRole("button", { name: "Save Paperwork Renewal" });
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    await waitFor(() => expect(storedDays).toBe(days));
    await waitFor(() => expect(reads).toEqual([365, ...choices.slice(0, index + 1)]));
  }
  expect(writes).toEqual(choices);
  expect(api.post).toHaveBeenCalledTimes(3);
  expect(receipts.size).toBe(3);
});

test("Settings hides paperwork renewal when its server offer is off", async () => {
  mockUser = { id: "manager", barn_id: "barn", role: "barn_manager" };
  api.get.mockImplementation(async url => {
    if (url === "/account/context") return managerContext;
    if (url === "/barn") return { data: {
      id: "barn", paperwork_renewal_enabled: false, paperwork_renewal_stored: true, paperwork_renewal_days: 730,
    } };
    if (url === "/editor-sources/paperwork_renewal") throw { response: { status: 404 } };
    return { data: {} };
  });
  await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
  expect(screen.getByTestId("barn-clock-card")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Paperwork Renewal" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save Paperwork Renewal" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("Open Editor returns a paperwork renewal draft to Settings in the current manager and barn scope", async () => {
  mockUser = { id: "manager", barn_id: "acct_owner_manager", role: "horse_owner" };
  const active = jest.spyOn(activeBarn, "get").mockReturnValue("active-barn");
  try {
    api.get.mockImplementation(async url => {
      if (url === "/account/context") return managerContext;
      if (url === "/recovery-drafts/catalogue") return { data: { items: [{
        draft_id: "renewal-draft", adapter: "paperwork_renewal", subject_id: "active-barn",
        revision: 1, state: "active", can_restore: false,
      }] } };
      if (url === "/barn") return { data: {
        id: "active-barn", paperwork_renewal_enabled: true, paperwork_renewal_stored: true, paperwork_renewal_days: 730,
      } };
      if (url === "/editor-sources/paperwork_renewal") return { data: { source_version: "active-policy" } };
      return { data: {} };
    });
    render(<MemoryRouter initialEntries={["/account/private-drafts"]}><Routes>
      <Route path="/account/private-drafts" element={<PrivateDrafts />} />
      <Route path="/settings" element={<Settings />} />
    </Routes></MemoryRouter>);
    const link = await screen.findByRole("link", { name: "Open Editor" });
    fireEvent.click(link);
    expect(await screen.findByRole("spinbutton", { name: "Paperwork renewal days" })).toHaveValue(730);
    const scope = { _expectedUser: "manager", _expectedBarn: "active-barn" };
    expect(api.get).toHaveBeenCalledWith("/recovery-drafts/catalogue", { ...scope, params: { state: "active" } });
    expect(api.get).toHaveBeenCalledWith("/editor-sources/paperwork_renewal", { ...scope, params: { subject_id: "active-barn" } });
    expect(api.get).toHaveBeenCalledWith("/barn", scope);
    expect(api.post).not.toHaveBeenCalled();
  } finally {
    active.mockRestore();
  }
});

describe("paperwork renewal recovery lifecycle", () => {
  const source = "/editor-sources/paperwork_renewal";
  const save = "/editor-commands/paperwork_renewal/save";
  const open = "/recovery-drafts/open";
  const rawKey = Buffer.alloc(32, 7).toString("base64");
  const binding = {
    draft_id: "renewal-draft", adapter: "paperwork_renewal", user_id: "manager", barn_id: "barn",
    subject_id: "barn", record_id: null, source_version: "everyday-editor:v1", schema_version: 1,
  };
  const state = (days, pendingCreate = null) => ({
    form: { paperwork_renewal_days: days }, baseVersion: "policy-current", pendingCreate,
  });
  const serviceError = status => ({ response: { status } });
  const renderSettings = () => render(<MemoryRouter initialEntries={["/settings"]}><Settings /></MemoryRouter>);
  const saveButton = () => screen.queryByRole("button", { name: "Save Paperwork Renewal" });
  const expectSaveUnavailable = () => { if (saveButton()) expect(saveButton()).toBeDisabled(); };
  const receiptConfig = { _expectedUser: "manager", _expectedBarn: "barn" };
  let originals;
  let revision, snapshot, offered, failSource, failRecovery, checkReceipt;

  const draft = () => ({ data: { binding, draft_id: binding.draft_id, key_b64: rawKey, revision, snapshot } });

  beforeEach(() => {
    mockRealRecovery = true;
    mockUser = { id: "manager", barn_id: "barn", role: "barn_manager" };
    const { TextDecoder, TextEncoder } = require("util");
    const globals = { crypto: require("crypto").webcrypto, TextDecoder, TextEncoder };
    originals = Object.fromEntries(Object.keys(globals).map(name => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
    for (const [name, value] of Object.entries(globals)) Object.defineProperty(globalThis, name, { value, configurable: true });
    mockDraftJournal = { list: jest.fn(async () => []), put: jest.fn(async () => []),
      acknowledge: jest.fn(async () => true), finish: jest.fn(async () => {}), archive: jest.fn(async () => {}) };
    revision = 0; snapshot = null; offered = true; failSource = false; failRecovery = false; checkReceipt = null;
    api.get.mockImplementation(async (url, config) => {
      if (url === "/account/context") return managerContext;
      if (url === "/barn") return { data: {
        id: "barn", paperwork_renewal_enabled: offered, paperwork_renewal_stored: true, paperwork_renewal_days: 730,
      } };
      if (url === source) {
        if (!offered) throw serviceError(404);
        if (failSource && api.post.mock.calls.some(([path]) => path === open)) {
          failSource = false;
          throw serviceError(503);
        }
        return { data: { source_version: "policy-current", ...(config?.params?.review ? {
          review: [{ label: "current barn interval", values: { paperwork_renewal_days: 730 } }],
        } : {}) } };
      }
      if (url === `/recovery-drafts/${binding.draft_id}`) return draft();
      if (url === "/recovery-drafts/catalogue") return { data: { items: [{
        draft_id: binding.draft_id, adapter: binding.adapter, subject_id: "barn", state: "active", revision,
      }] } };
      if (url.startsWith(`${save}/`)) return checkReceipt();
      return { data: {} };
    });
    api.post.mockImplementation(async url => {
      if (url === open) {
        if (failRecovery) { failRecovery = false; throw serviceError(503); }
        return draft();
      }
      return { data: {} };
    });
    api.put.mockImplementation(async (_url, body) => {
      revision += 1;
      snapshot = { revision, nonce_b64: body.nonce_b64, ciphertext_b64: body.ciphertext_b64 };
      return { data: { revision } };
    });
  });

  afterEach(() => {
    mockRealRecovery = false;
    for (const [name, descriptor] of Object.entries(originals)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  });

  test.each(["never enabled", "paused with a saved interval"])(
    "ordinary Settings leaves protected recovery untouched when paperwork renewal is %s", async status => {
      offered = false;
      if (status === "never enabled") {
        const read = api.get.getMockImplementation();
        api.get.mockImplementation(async (url, config) => url === "/barn"
          ? { data: { id: "barn", paperwork_renewal_enabled: false, paperwork_renewal_stored: false, paperwork_renewal_days: 365 } }
          : read(url, config));
      }
      await act(async () => { renderSettings(); });
      expect(screen.getByTestId("barn-clock-card")).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: "Paperwork Renewal" })).not.toBeInTheDocument();
      expect([...api.get.mock.calls, ...api.post.mock.calls, ...api.put.mock.calls]
        .filter(([url]) => url.startsWith("/recovery-drafts"))).toEqual([]);
    },
  );

  test("enabled Settings exposes retained paperwork copies before allowing a save", async () => {
    const key = await importDraftKey(rawKey);
    revision = 1;
    snapshot = { revision, ...await encryptDraft(key, binding, 1, state(730)) };
    mockDraftJournal.list.mockResolvedValue([{
      id: "offline-copy", write_id: "offline-write", draft_id: binding.draft_id, expected_revision: 0, revision: 1,
      ...await encryptDraft(key, binding, 1, state(540)),
    }]);
    renderSettings();
    const review = await screen.findByRole("button", { name: "Review retained copies" });
    expectSaveUnavailable();
    fireEvent.click(review);
    expect(await screen.findByText(/Copy saved to your account/)).toBeInTheDocument();
    expect(screen.getByText(/Saved private copy on this device/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Continue with this copy" }).length).toBeGreaterThanOrEqual(2);
    expectSaveUnavailable();
    expect(api.post.mock.calls.some(([url]) => url === save)).toBe(false);
  });

  test.each(["recovery service", "editor source"])(
    "enabled Settings can retry an initial paperwork %s failure before saving", async failure => {
      failRecovery = failure === "recovery service";
      failSource = failure === "editor source";
      renderSettings();
      const retry = await screen.findByRole("button", {
        name: failure === "recovery service" ? /retry.*recovery|try again/i : /review current renewal interval|retry.*(source|paperwork)|try again/i,
      });
      expectSaveUnavailable();
      fireEvent.click(retry);
      const next = await waitFor(() => {
        const action = screen.queryByRole("button", { name: "Continue With My Entry" }) || saveButton();
        expect(action).toBeEnabled();
        return action;
      });
      if (next !== saveButton()) {
        expectSaveUnavailable();
        fireEvent.click(next);
      }
      expect(await screen.findByRole("spinbutton", { name: "Paperwork renewal days" })).toHaveValue(730);
      await waitFor(() => expect(saveButton()).toBeEnabled());
      expect(api.post.mock.calls.some(([url]) => url === save)).toBe(false);
    },
  );

  test("enabled Settings can reopen private recovery after its initial open conflicts", async () => {
    api.post.mockImplementationOnce(async url => {
      expect(url).toBe(open);
      throw { response: { status: 409, data: { detail: { code: "recovery_conflict" } } } };
    });
    renderSettings();
    expect(await screen.findByText(/private draft conflict/i)).toBeInTheDocument();
    expectSaveUnavailable();
    fireEvent.click(await screen.findByRole("button", { name: /(?:reopen|retry).*recovery/i }));
    expect(await screen.findByRole("spinbutton", { name: "Paperwork renewal days" })).toHaveValue(730);
    await waitFor(() => expect(saveButton()).toBeEnabled());
    const opens = api.post.mock.calls.filter(([url]) => url === open);
    expect(opens).toHaveLength(2);
    expect(opens[1]).toEqual(opens[0]);
    expect(opens[1][2]).toEqual(receiptConfig);
    expect(api.post.mock.calls.some(([url]) => url === save)).toBe(false);
  });

  test("explicit device discovery after pause checks a locally preserved paperwork receipt without resubmitting", async () => {
    const records = new Map();
    mockDraftJournal.put.mockImplementation(async record => { records.set(record.id, record); return []; });
    mockDraftJournal.list.mockImplementation(async id => [...records.values()].filter(record => record.draft_id === id));
    mockDraftJournal.adopt = jest.fn(async (record, id) => {
      const adopted = { ...record, id };
      records.delete(record.id);
      records.set(id, adopted);
      return adopted;
    });
    mockDraftJournal.draftIds = jest.fn(async () => [...new Set([...records.values()].map(record => record.draft_id))]);
    api.put.mockRejectedValue(serviceError(503));
    const recoveryPost = api.post.getMockImplementation();
    api.post.mockImplementation(async (url, ...args) => {
      if (url === save) throw { message: "The save reply was lost." };
      return recoveryPost(url, ...args);
    });

    const first = renderSettings();
    const input = await screen.findByRole("spinbutton", { name: "Paperwork renewal days" });
    fireEvent.change(input, { target: { value: "540" } });
    fireEvent.click(saveButton());
    await screen.findByRole("button", { name: "Check Action Receipt" });
    expect(await screen.findByText("The save reply was lost.")).toBeInTheDocument();
    const submissions = api.post.mock.calls.filter(([url]) => url === save);
    expect(submissions).toHaveLength(1);
    const [, submitted, submitScope] = submissions[0];
    expect(submitScope).toEqual(receiptConfig);
    const retained = [...records.values()];
    expect(retained).toHaveLength(1);
    expect(retained[0]).toMatchObject({ draft_id: binding.draft_id, expected_revision: 0, acknowledged: false });
    expect(await decryptDraft(await importDraftKey(rawKey), binding, retained[0])).toEqual(
      state("540", { request_id: submitted.request_id, action: "save", state: "unknown" }),
    );
    expect(snapshot).toBeNull();
    first.unmount();

    offered = false;
    const read = api.get.getMockImplementation();
    api.get.mockImplementation(async (url, config) => {
      if (url === "/recovery-drafts/catalogue") return { data: { items: [] } };
      if (url === "/recovery-drafts" && config?.params?.adapter === binding.adapter) {
        expect(config).toMatchObject(receiptConfig);
        return { data: { drafts: [{
          draft_id: binding.draft_id, subject_id: binding.subject_id, record_id: null, source_version: binding.source_version,
        }], has_more: false } };
      }
      return read(url, config);
    });
    checkReceipt = jest.fn().mockResolvedValue({ data: {
      request_id: submitted.request_id, adapter: binding.adapter, action: "save", state: "completed",
      result: { ok: true, status: "saved" },
    } });
    const postCount = api.post.mock.calls.length;
    render(<MemoryRouter initialEntries={["/account/private-drafts"]}><Routes>
      <Route path="/account/private-drafts" element={<PrivateDrafts />} />
      <Route path="/settings" element={<Settings />} />
    </Routes></MemoryRouter>);
    await screen.findByText(/no accessible active drafts/i);
    expect(screen.queryByRole("link", { name: "Open Editor" })).not.toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(postCount);
    fireEvent.click(await screen.findByRole("button", { name: /(?:find|check|recover).*this device/i }));
    fireEvent.click(await screen.findByRole("link", { name: "Open Editor" }));
    const check = await screen.findByRole("button", { name: "Check Action Receipt" });
    expect(checkReceipt).not.toHaveBeenCalled();
    expectSaveUnavailable();
    fireEvent.click(check);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Check Action Receipt" })).not.toBeInTheDocument());
    expect(api.get).toHaveBeenCalledWith(`${save}/${submitted.request_id}`, receiptConfig);
    expect(checkReceipt).toHaveBeenCalledTimes(1);
    const recoveryOpens = api.post.mock.calls.slice(postCount).filter(([url]) => url === open);
    expect(recoveryOpens.length).toBeGreaterThan(0);
    expect(recoveryOpens.every(([, body, scope]) => body.draft_id === binding.draft_id
      && scope._expectedUser === binding.user_id && scope._expectedBarn === binding.barn_id)).toBe(true);
    expect(api.post.mock.calls.filter(([url]) => url === save)).toHaveLength(1);
  });

  test("explicit draft navigation after pause checks the original paperwork receipt without submitting", async () => {
    offered = false;
    const requestId = "already-submitted-renewal";
    const receipt = { request_id: requestId, adapter: binding.adapter, action: "save" };
    const key = await importDraftKey(rawKey);
    revision = 1;
    snapshot = { revision, ...await encryptDraft(key, binding, 1, state(730, { request_id: requestId, action: "save", state: "unknown" })) };
    checkReceipt = jest.fn().mockResolvedValueOnce({ data: { ...receipt, state: "pending" } })
      .mockResolvedValueOnce({ data: { ...receipt, state: "completed", result: { ok: true, status: "saved" } } });
    render(<MemoryRouter initialEntries={["/account/private-drafts"]}><Routes>
      <Route path="/account/private-drafts" element={<PrivateDrafts />} />
      <Route path="/settings" element={<Settings />} />
    </Routes></MemoryRouter>);
    const link = await screen.findByRole("link", { name: "Open Editor" });
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(link);
    const check = await screen.findByRole("button", { name: "Check Action Receipt" });
    expect(api.post).toHaveBeenCalledWith(open, expect.objectContaining({ draft_id: binding.draft_id }), receiptConfig);
    expect(checkReceipt).not.toHaveBeenCalled();
    expectSaveUnavailable();
    fireEvent.click(check);
    await screen.findByText(/still awaiting a verified receipt/);
    await waitFor(() => expect(check).toBeEnabled());
    fireEvent.click(check);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Check Action Receipt" })).not.toBeInTheDocument());
    expect(api.get.mock.calls.filter(([url]) => url.startsWith(`${save}/`))).toEqual([
      [`${save}/${requestId}`, receiptConfig], [`${save}/${requestId}`, receiptConfig],
    ]);
    expect(api.post.mock.calls.some(([url]) => url === save)).toBe(false);
    expectSaveUnavailable();
  });
});

// Phone notifications PR 1: everyone may get notices on their phone, so the card is on Settings for every role. It
// shows nothing until GET /notifications/phone answers, which it doesn't while COMMS_FEATURES omits phone_notifications.
test.each(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "rider", "parent",
  "veterinarian", "farrier"])("the phone notifications card is on Settings for %s", async (role) => {
  mockUser = { id: "u", barn_id: "barn", role };
  await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
  expect(screen.queryAllByTestId("phone-notifications-card-mock")).toHaveLength(1);
});
