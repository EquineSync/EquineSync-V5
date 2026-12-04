import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import Settings from "./Settings";
import PrivateDrafts from "./PrivateDrafts";
import { activeBarn, api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn(), logout: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn().mockResolvedValue({ data: {} }), post: jest.fn(), put: jest.fn() } }));
jest.mock("../components/QuietHoursCard", () => ({ __esModule: true, default: () => <div data-testid="barn-clock-card" /> }));
jest.mock("../components/DelegationCard", () => ({ __esModule: true, default: () => null }));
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
jest.mock("../components/PrivateCustodyControls", () => ({ __esModule: true, default: () => null }));
jest.mock("../hooks/useProtectedDraft", () => () => ({
  ready: true,
  preserve: jest.fn(async () => true),
  complete: jest.fn(async () => true),
  guardLeave: action => action(),
}));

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
    const save = screen.getByRole("button", { name: "Save paperwork renewal" });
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
    const save = await screen.findByRole("button", { name: "Save paperwork renewal" });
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
  expect(screen.queryByRole("heading", { name: "Paperwork renewal" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save paperwork renewal" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("Open editor returns a paperwork renewal draft to Settings in the current manager and barn scope", async () => {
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
    const link = await screen.findByRole("link", { name: "Open editor" });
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
