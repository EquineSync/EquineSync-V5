// C72: the "Care Ledger had" note. The server sends it only to barn management, at the barn it was made at, with C72
// on, while it differs from the horse record; the ledger shows it under its field and never sends it back.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
const mockExecute = jest.fn();
let mockEditor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr", barn_id: "barn", role: "barn_manager" } }) }));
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
import CareLedgerTab, { renderStallStructured, renderTurnoutStructured } from "./CareLedgerTab";

// A moved horse: neither field set on the horse record yet, both old values kept as notes for management to decide.
const MOVED = {
  horse: { id: "h1", name: "Comet" }, view: "staff", profile: {}, daily_checks: [], alerts: [], history: [],
  turnout: { structured: { pasture_paddock_assignment: "North", ledger_had: { turnout_group: "geldings" } } },
  stall_bedding: { structured: { ledger_had: { stall_number: "A1" } } },
};
const show = (data) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horse-ledger/h1" ? data : { items: [] } }));
  return render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
};
const rowOf = (label) => screen.getAllByText(label).map((el) => el.parentElement);
const follows = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
beforeEach(() => { jest.clearAllMocks(); mockExecute.mockResolvedValue(true); });

test("the page shows both notes for a moved horse, each under its empty field", async () => {
  show(MOVED);
  const stallNote = await screen.findByTestId("ledger-had-stall_number");
  expect(stallNote).toHaveTextContent("Care Ledger had: A1");
  expect(stallNote).toHaveTextContent("It clears when the field's value changes, or when you dismiss it.");
  const [stallRow] = rowOf("Stall");
  expect(stallRow).toHaveTextContent("—");
  expect(follows(stallRow, stallNote)).toBe(true);
  const groupNote = screen.getByTestId("ledger-had-turnout_group");
  expect(groupNote).toHaveTextContent("Care Ledger had: geldings");
  const [groupRow] = rowOf("Group");
  expect(groupRow).toHaveTextContent("—");
  expect(follows(groupRow, groupNote)).toBe(true);
});

test("Dismiss posts the note's section and field, then reloads the ledger", async () => {
  show(MOVED);
  api.post.mockResolvedValue({ data: { ok: true, dismissed: true } });
  fireEvent.click(await screen.findByTestId("ledger-had-dismiss-turnout_group"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-ledger/h1/ledger-had/dismiss",
                                                            { section: "turnout", field: "turnout_group" }));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/horse-ledger/h1").length).toBe(2));
});

test("a dismiss that succeeds is not reported as failed when the quiet reload fails", async () => {
  show(MOVED);
  api.post.mockResolvedValue({ data: { ok: true, dismissed: true } });
  let calls = 0;
  api.get.mockImplementation((url) => {
    if (url !== "/horse-ledger/h1") return Promise.resolve({ data: { items: [] } });
    calls += 1;   // only the reloads: show() made the first load
    return calls === 1 ? Promise.reject(new Error("blip")) : Promise.resolve({ data: MOVED });
  });
  fireEvent.click(await screen.findByTestId("ledger-had-dismiss-turnout_group"));
  await waitFor(() => expect(calls).toBe(2));   // the failed quiet reload falls back to the full one
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a dismiss that fails says so and keeps the note", async () => {
  show(MOVED);
  api.post.mockRejectedValue(new Error("network"));
  fireEvent.click(await screen.findByTestId("ledger-had-dismiss-stall_number"));
  expect(await screen.findByRole("alert")).toHaveTextContent("The note could not be dismissed");
  expect(screen.getByTestId("ledger-had-stall_number")).toBeInTheDocument();
});

test("saving the stall drawer never sends the note back", async () => {
  show({ ...MOVED, stall_bedding: { structured: { bedding_type: "shavings", ledger_had: { stall_number: "A1" } } } });
  fireEvent.click(await screen.findByTestId("horse-ledger-edit-stall_bedding"));
  fireEvent.change(screen.getByTestId("horse-ledger-stall_bedding-field-bedding_type"), { target: { value: "straw" } });
  fireEvent.click(screen.getByTestId("horse-ledger-drawer-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  const [, data] = mockExecute.mock.calls[0];
  expect(data.stall_bedding.bedding_type).toBe("straw");
  expect(JSON.stringify(data)).not.toContain("ledger_had");
});

test("the stall rows are as before, with the note between Stall and Bedding", () => {
  render(renderStallStructured({ stall_number: "B2", bedding_type: "straw", bedding_depth_preference: "deep",
                                 banked_bedding_required: true, ledger_had: { stall_number: "A1" } }));
  expect(rowOf("Stall")[0]).toHaveTextContent("B2");
  expect(rowOf("Bedding type")[0]).toHaveTextContent("straw");
  expect(rowOf("Depth")[0]).toHaveTextContent("deep");
  expect(rowOf("Banked")[0]).toHaveTextContent("Required");
  const note = screen.getByTestId("ledger-had-stall_number");
  expect(follows(rowOf("Stall")[0], note) && follows(note, rowOf("Bedding type")[0])).toBe(true);
});

test("no note, no note line; a group shows once; a note for another field or an empty one is not shown", () => {
  render(<>
    {renderStallStructured({ stall_number: "B2" })}
    {renderTurnoutStructured({ turnout_group: "mares", ledger_had: { stall_number: "A1" } })}
    {renderTurnoutStructured({ ledger_had: { turnout_group: "" } })}
  </>);
  expect(screen.queryByText(/Care Ledger had/)).toBeNull();
  expect(screen.getAllByText("Group")).toHaveLength(1);
  expect(rowOf("Banked")[0]).toHaveTextContent("—");
});

test("without a dismiss handler the note has no Dismiss button", () => {
  render(renderStallStructured({ stall_number: "B2", ledger_had: { stall_number: "A1" } }));
  expect(screen.getByTestId("ledger-had-stall_number")).toBeInTheDocument();
  expect(screen.queryByTestId("ledger-had-dismiss-stall_number")).toBeNull();
});
