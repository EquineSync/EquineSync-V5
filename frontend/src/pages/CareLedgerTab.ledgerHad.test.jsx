// C72: the "Care Ledger had" note. The server sends it only to barn management, at the horse's own barn, with C72 on;
// the ledger shows it under the field it belongs to, and saying a save clears it.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() }, activeBarn: { get: () => "barn" }, fmtDateTime: (s) => s }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), subscribe: () => () => {} }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({}) }));
import { renderStallStructured, renderTurnoutStructured } from "./CareLedgerTab";

test("the stall shows the horse record's value and the old ledger value as a note", () => {
  render(renderStallStructured({ stall_number: "B2", bedding_type: "straw", ledger_had: { stall_number: "A1" } }));
  expect(screen.getByText("B2")).toBeInTheDocument();
  const note = screen.getByTestId("ledger-had-stall_number");
  expect(note).toHaveTextContent("Care Ledger had: A1");
  expect(note).toHaveTextContent("Saving this field clears the note.");
});

test("a moved horse's group the barn has not set yet shows an empty group with the note beneath", () => {
  render(renderTurnoutStructured({ pasture_paddock_assignment: "North", ledger_had: { turnout_group: "geldings" } }));
  expect(screen.getByText("Group")).toBeInTheDocument();
  expect(screen.getByTestId("ledger-had-turnout_group")).toHaveTextContent("Care Ledger had: geldings");
});

test("no note, no note line; a group without a note shows once", () => {
  render(<>{renderStallStructured({ stall_number: "B2" })}{renderTurnoutStructured({ turnout_group: "mares" })}</>);
  expect(screen.queryByTestId("ledger-had-stall_number")).toBeNull();
  expect(screen.queryByTestId("ledger-had-turnout_group")).toBeNull();
  expect(screen.getAllByText("Group")).toHaveLength(1);
});

test("a note for another field is not shown here", () => {
  render(renderTurnoutStructured({ turnout_group: "mares", ledger_had: { stall_number: "A1" } }));
  expect(screen.queryByTestId("ledger-had-turnout_group")).toBeNull();
  expect(screen.queryByText(/Care Ledger had/)).toBeNull();
});
