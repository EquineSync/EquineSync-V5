// #1888, the fresh review of 21ec116f (finding 1): the held-save exit reaches the person it is for. A manager demoted to
// trainer with turnout-plan authority (the backend's "planner") sees the care-plan panel without its form, so their
// care-plan draft is never opened and its plan_fields_only refusal never arrives. The Care Ledger tells the panel they
// are plan-only, and the panel asks the exit, by the form's own context and without clearing anything, whether a save
// that tells the owner is held for them: shown only when one is. The real Care Ledger and care editor hooks run; the
// private-draft store, the session and the network are stand-ins.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
let mockActor = { id: "planner", barn_id: "barn", role: "trainer" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: () => () => {} }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../components/OwnerReadsHint", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import CareLedgerTab from "./CareLedgerTab";

const HELD = "/recovery-drafts/held-save";
const CONTEXT = { adapter: "care_editor_plan_change", subject_id: "h1", record_id: null, source_version: "everyday-editor:v1" };
const ledger = (planner) => ({ horse: { id: "h1", name: "Comet" }, view: "staff", profile: {}, daily_checks: [], alerts: [], history: [],
  turnout: { structured: { turnout_group: "Mares" } }, plan_fields: { turnout: ["pasture_paddock_assignment", "turnout_group"] },
  plan_fields_editor: planner });
const probes = () => api.post.mock.calls.filter(([path]) => path === HELD);

function show({ role = "trainer", planner = true, held } = {}) {
  mockActor = { id: "planner", barn_id: "barn", role };
  useProtectedDraft.mockImplementation(({ enabled }) => ({ status: enabled ? "ready" : "inactive", ready: !!enabled,
    guardLeave: (action) => action(), preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }));
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horse-ledger/h1" ? ledger(planner)
    : url === "/horse-ledger/h1/care-plan-changes" ? { owner_view: false, changes: [] } : { items: [], source_version: "source-1" } }));
  api.post.mockImplementation((path) => (path === HELD ? held() : Promise.reject(new Error("unexpected"))));
  return render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
}

beforeEach(() => { jest.clearAllMocks(); });

// The lead's ruling on 6c169ce1 (#1888, comment 7635444671): each of the three answers offers the exit.
test.each(["saved", "not_saved", "not_confirmed"])(
  "a plan-only holder of a held save that tells the owner (%s) is offered the exit, and its form stays closed", async (change) => {
  show({ held: () => Promise.resolve({ data: { change, cleared: false } }) });
  expect(await screen.findByTestId("care-plan-held-save")).toHaveTextContent(
    "The care plan holds a save of yours that tells the owner, and you can no longer tell the owner.");
  expect(probes()).toEqual([[HELD, { ...CONTEXT, clear: false }, expect.anything()]]);   // asked once, clearing nothing
  expect(screen.queryByTestId("care-plan-change-form")).not.toBeInTheDocument();
  expect(useProtectedDraft.mock.calls.filter(([a]) => a.adapter === CONTEXT.adapter).some(([a]) => a.enabled)).toBe(false);
});

test.each([
  ["no held save", 404, "recovery_not_found"],
  ["a held save that tells no owner", 409, "held_save_not_told"],
])("a plan-only person with %s is offered no exit", async (_name, status, code) => {
  show({ held: () => Promise.reject({ response: { status, data: { detail: { code, message: "refused" } } } }) });
  await waitFor(() => expect(probes()).toHaveLength(1));
  await screen.findByTestId("care-plan-changes-empty");
  expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument();
});

// The fresh review of e5c7b5e6 (finding 2): the probe offers the exit only on one of the three answers. The earlier
// yes-or-no answer, or another word, is no answer: no exit is offered.
test.each([["a yes-or-no answer", { change_saved: true, cleared: false }], ["another word", { change: "partly", cleared: false }]])(
  "a plan-only person whose probe gets %s is offered no exit", async (_name, data) => {
  show({ held: () => Promise.resolve({ data }) });
  await waitFor(() => expect(probes()).toHaveLength(1));
  await screen.findByTestId("care-plan-changes-empty");
  expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument();
});

test("a clear whose answer was lost is not offered again: the held save is already cleared", async () => {
  show({ held: () => Promise.resolve({ data: { change: "not_saved", cleared: true } }) });
  await waitFor(() => expect(probes()).toHaveLength(1));
  await screen.findByTestId("care-plan-changes-empty");
  expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument();
});

test.each([["a trainer with no plan authority", "trainer", false], ["a barn manager, whose form tells them", "barn_manager", true]])(
  "no exit is asked for %s", async (_name, role, planner) => {
    show({ role, planner, held: () => Promise.resolve({ data: { change: "saved", cleared: false } }) });
    await screen.findByTestId("care-plan-changes-empty");
    expect(probes()).toEqual([]);
    expect(screen.queryByTestId("care-plan-held-save")).not.toBeInTheDocument();
  });

// FF-39-R003: the staff view asks for this horse's daily-check key while the page is open, so a check recorded after
// the connection drops can still be stored encrypted.
test("the staff view asks for the horse's daily-check key as the page opens", async () => {
  const { prepareDailyCheckKey } = require("../lib/writeQueue");
  show({ held: () => Promise.reject({ response: { status: 404, data: { detail: { code: "recovery_not_found" } } } }) });
  await screen.findByTestId("horse-ledger-section-daily_checks");
  expect(prepareDailyCheckKey).toHaveBeenCalledWith("h1");
});

test("the staff view asks for the key again when the connection comes back", async () => {
  const { prepareDailyCheckKey } = require("../lib/writeQueue");
  show({ held: () => Promise.reject({ response: { status: 404, data: { detail: { code: "recovery_not_found" } } } }) });
  await screen.findByTestId("horse-ledger-section-daily_checks");
  prepareDailyCheckKey.mockClear();
  window.dispatchEvent(new Event("online"));
  expect(prepareDailyCheckKey).toHaveBeenCalledWith("h1");
});
