// FF-08-R002 (QR-094): someone with turnout plan authority who is not a barn manager edits only the turnout group,
// turnout location from the Care Ledger (QR-094, founder 7 Oct 2026); the stall stays with barn managers.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
let mockActor = { id: "trainer-1", barn_id: "barn", role: "trainer" };
const mockExecute = jest.fn();
let mockEditor;  // one stable editor object, as the real hook keeps its callbacks stable across renders
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), subscribe: () => () => {} }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => {
  if (!mockEditor) {
    mockEditor = { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
      capture: () => () => true, guardLeave: (action) => action(), execute: (...a) => mockExecute(...a),
      read: (...a) => require("../lib/api").api.get(...a) };
  }
  return mockEditor;
} }));
import { api } from "../lib/api";
import CareLedgerTab from "./CareLedgerTab";

const ledger = (extra) => ({
  horse: { id: "h1", name: "Comet" }, view: "staff", profile: {}, daily_checks: [], alerts: [], history: [],
  turnout: { structured: { turnout_group: "Mares", pasture_paddock_assignment: "North", buddies: "Juno" } },
  stall_bedding: { structured: { stall_number: "A1", bedding_type: "shavings" } },
  plan_fields: { turnout: ["pasture_paddock_assignment", "turnout_group"] },
  ...extra,
});
const show = (data) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horse-ledger/h1" ? data : { items: [] } }));
  return render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
};
beforeEach(() => { jest.clearAllMocks(); mockActor = { id: "trainer-1", barn_id: "barn", role: "trainer" }; mockExecute.mockResolvedValue(true); });

test("a planner gets Edit on turnout only, and the drawer offers only the plan fields", async () => {
  show(ledger({ plan_fields_editor: true }));
  fireEvent.click(await screen.findByTestId("horse-ledger-edit-turnout"));
  expect(screen.getByTestId("horse-ledger-turnout-field-turnout_group")).toBeInTheDocument();
  expect(screen.getByTestId("horse-ledger-turnout-field-pasture_paddock_assignment")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-ledger-turnout-field-buddies")).toBeNull();
  expect(screen.queryByTestId("horse-ledger-edit-feeding")).toBeNull();
  expect(screen.queryByTestId("horse-ledger-edit-handling_behavior")).toBeNull();
  expect(screen.queryByTestId("horse-ledger-edit-stall_bedding")).toBeNull();  // stall: open founder question
  fireEvent.change(screen.getByTestId("horse-ledger-turnout-field-turnout_group"), { target: { value: "Geldings" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("save", { turnout: { turnout_group: "Geldings", pasture_paddock_assignment: "North" } }));
});

test("without plan authority a trainer edits nothing; a barn manager still gets every field", async () => {
  const { unmount } = show(ledger({ plan_fields_editor: false }));
  await screen.findByTestId("horse-ledger-edit-feeding").catch(() => null); await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-ledger/h1", expect.anything()));
  expect(screen.queryByTestId("horse-ledger-edit-turnout")).toBeNull();
  unmount();
  mockActor = { id: "mgr-1", barn_id: "barn", role: "barn_manager" };
  show(ledger({ plan_fields_editor: false }));
  fireEvent.click(await screen.findByTestId("horse-ledger-edit-turnout"));
  expect(screen.getByTestId("horse-ledger-turnout-field-buddies")).toBeInTheDocument();
});

test("a refusal with a code shows its message, not an object", async () => {
  mockExecute.mockRejectedValue({ response: { data: { detail: { code: "plan_fields_only", message: "Ask a barn manager to change the rest." } } } });
  show(ledger({ plan_fields_editor: true }));
  fireEvent.click(await screen.findByTestId("horse-ledger-edit-turnout"));
  fireEvent.change(screen.getByTestId("horse-ledger-turnout-field-turnout_group"), { target: { value: "Geldings" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  expect(await screen.findByText("Ask a barn manager to change the rest.")).toBeInTheDocument();
});
