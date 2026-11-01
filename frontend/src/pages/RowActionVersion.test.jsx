import React from "react";
import { act, render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ArenaSchedule from "./ArenaSchedule";
import Equipment from "./Equipment";
import { api } from "../lib/api";

// Found on staging (31 Oct): after an item was added through the page's add sheet, the next row action (archive,
// condition) was refused "The module changed", because the row-action editor still held the version read when the
// page opened. Every reload of the list now refreshes that version, before the list itself is read (lead review: a
// change between the two reads must be refused, never overwritten).
const mockOrder = [];
const mockRefresh = jest.fn();
const mockCapture = () => () => true;
let mockAdded;
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => (props) => { mockAdded = props.onCreated; return null; });
jest.mock("../components/CareEditorStatus", () => () => null);
jest.mock("../components/ArenaResourcesCard", () => () => null);
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager", barn_id: "b" } }) }));
jest.mock("../hooks/useWorkspaceEditor", () => () => ({ capture: mockCapture, requestConfig: undefined, busy: false, locked: false,
  disabled: false, execute: jest.fn(), refreshSource: mockRefresh }));
jest.mock("../hooks/useOperationalRecovery", () => () => ({ capture: mockCapture, requestConfig: undefined, busy: false,
  disabled: false, recovery: {}, setError: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

beforeEach(() => {  // the project's Jest config resets mock implementations between tests
  mockOrder.length = 0; mockAdded = undefined;
  mockRefresh.mockReset(); mockRefresh.mockImplementation(async () => { mockOrder.push("refresh"); return true; });
});

test.each([
  ["Equipment", Equipment, "/feature-modules/equipment"],
  ["Arena Schedule", ArenaSchedule, "/feature-modules/arena-schedule"],
])("%s: adding through the sheet refreshes the row actions' version, read before the list", async (_name, Page, list) => {
  api.get.mockImplementation((url) => {
    if (url === list) mockOrder.push("list");
    return Promise.resolve({ data: { records: [], share: { enabled: true, title: "T" }, share_state: { state: "published" },
                                     blocks: [], source_version: "v1", data: { note: "" } } });
  });
  render(<MemoryRouter><Page /></MemoryRouter>);
  await waitFor(() => expect(mockRefresh).toHaveBeenCalledTimes(1));
  expect(mockOrder).toEqual(["refresh", "list"]);
  await act(async () => { await mockAdded(); });
  expect(mockRefresh).toHaveBeenCalledTimes(2);
  expect(mockOrder).toEqual(["refresh", "list", "refresh", "list"]);
});
