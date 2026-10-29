import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Equipment from "./Equipment";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => (props) => <div data-testid="quick-add" data-initial={JSON.stringify(props.initialValues)} />);
jest.mock("../components/CareEditorStatus", () => () => null);
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager", barn_id: "b" } }) }));
jest.mock("../hooks/useWorkspaceEditor", () => () => ({ capture: () => () => true, requestConfig: undefined, busy: false, locked: false, disabled: false, execute: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

test("an item with no recorded condition is not counted or shown as good", async () => {
  api.get.mockResolvedValue({ data: { records: [
    { id: "e1", data: { name: "Saddle", category: "tack" } },
    { id: "e2", data: { name: "Bridle", category: "tack", condition: "good" } },
  ] } });
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  expect(await screen.findByTestId("equipment-condition-e1")).toHaveTextContent("condition not recorded");
  expect(screen.getByTestId("equipment-condition-e2")).toHaveTextContent("good");
  expect(screen.getByTestId("equipment-condition-unrecorded")).toHaveTextContent("1 item has no condition recorded");
  expect(JSON.parse(screen.getByTestId("quick-add").dataset.initial)).toEqual({ category: "tack" });
  expect(screen.getByTestId("equipment-unavailable")).toHaveTextContent("Loans, check-out and returns");
});

test("with the owner on the record, each item shows its owner and a client claim is never shown as barn property (B7)", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/equipment-ownership/capabilities" ? { enabled: true }
    : url === "/equipment-ownership/unresolved" ? [{ item_id: "e2", claimed_owner_name: "Dana" }]
    : { records: [{ id: "e1", data: { name: "Saddle", condition: "good" } }, { id: "e2", data: { name: "Bridle", condition: "good" } }] } }));
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  expect(await screen.findByTestId("equipment-card-e1")).toHaveTextContent("Barn property");
  expect(await screen.findByText("Claimed by Dana; not recorded on the item")).toBeInTheDocument();
});

test("when the claims cannot be read, no item is called barn property (B7)", async () => {
  api.get.mockImplementation((url) => url === "/equipment-ownership/unresolved" ? Promise.reject(new Error("offline"))
    : Promise.resolve({ data: url === "/equipment-ownership/capabilities" ? { enabled: true }
      : { records: [{ id: "e1", data: { name: "Saddle", condition: "good" } }] } }));
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  expect(await screen.findByTestId("equipment-card-e1")).toHaveTextContent("Owner unknown");
  expect(screen.getByTestId("equipment-card-e1")).not.toHaveTextContent("Barn property");
});
