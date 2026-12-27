// FF-06-R005 (lead, 11 Nov 2026): ending a provider's grant is never refused on a merged profile, and the server knows an
// ending by its body: the status alone. An archive that changes nothing else is sent as the status alone, so archiving a
// grant recorded without a category doesn't also send the form's "vet". Any other edit is sent as before, the category
// the form shows included.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
const mockExecute = jest.fn();
let mockEditor;  // one stable editor object, as the real hook keeps its callbacks stable across renders
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr-1", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: () => () => {} }));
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

const show = (assignment) => {
  const data = { horse: { id: "h1", name: "Comet" }, view: "staff", profile: {}, daily_checks: [], alerts: [], history: [],
    service_providers: [assignment] };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horse-ledger/h1" ? data : { items: [] } }));
  return render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
};
beforeEach(() => { jest.clearAllMocks(); mockExecute.mockResolvedValue(true); });

test.each([
  ["a grant recorded without a category", { id: "a1", name: "Old Vet", status: "active" }],
  ["a grant with every field", { id: "a1", name: "Old Vet", category: "farrier", interval_days: 42, is_primary_for_horse: true,
    notes: "Shoes", status: "active" }],
])("archiving %s sends its status and nothing else", async (_, assignment) => {
  show(assignment);
  fireEvent.click(await screen.findByTestId("horse-ledger-assignment-edit-a1"));
  fireEvent.change(screen.getByTestId("horse-ledger-assignment-field-status"), { target: { value: "archived" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { status: "archived" }));
});

test("an edit still sends the field the person changed", async () => {
  show({ id: "a1", name: "Old Vet", status: "active" });
  fireEvent.click(await screen.findByTestId("horse-ledger-assignment-edit-a1"));
  fireEvent.change(screen.getByTestId("horse-ledger-assignment-field-category"), { target: { value: "farrier" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { category: "farrier" }));
});

test("an ordinary edit of a grant with no category still records the category the form shows", async () => {
  show({ id: "a1", name: "Old Vet", status: "active" });
  fireEvent.click(await screen.findByTestId("horse-ledger-assignment-edit-a1"));
  fireEvent.change(screen.getByTestId("horse-ledger-assignment-field-notes"), { target: { value: "Spring visit" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { category: "vet", notes: "Spring visit" }));
});

test("archiving while changing something else sends both", async () => {
  show({ id: "a1", name: "Old Vet", category: "farrier", status: "active" });
  fireEvent.click(await screen.findByTestId("horse-ledger-assignment-edit-a1"));
  fireEvent.change(screen.getByTestId("horse-ledger-assignment-field-notes"), { target: { value: "Moved away" } });
  fireEvent.change(screen.getByTestId("horse-ledger-assignment-field-status"), { target: { value: "archived" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { notes: "Moved away", status: "archived" }));
});
