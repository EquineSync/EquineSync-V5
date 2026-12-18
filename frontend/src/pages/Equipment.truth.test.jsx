import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Equipment from "./Equipment";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => (props) => <div data-testid="quick-add" data-initial={JSON.stringify(props.initialValues)} />);
jest.mock("../components/CareEditorStatus", () => () => null);
let mockRole = "barn_manager";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: mockRole, barn_id: "b" } }) }));
let mockEqOptions = null;
const mockEqCapture = () => () => true;  // stable: a new capture each render would rerun load forever
jest.mock("../hooks/useWorkspaceEditor", () => (options) => { mockEqOptions = options; return { capture: mockEqCapture, requestConfig: undefined, busy: false, locked: false, disabled: false, execute: jest.fn() }; });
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

test("the not-available list names only features that are off here (FF-25-R011)", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/tack-setups/capabilities" ? { enabled: true }
    : url === "/tack-loans/capabilities" ? { enabled: false }
    : url === "/ai/equipment-comparison/capabilities" ? { enabled: true, configured: false }
    : { records: [{ id: "e1", data: { name: "Saddle", condition: "good" } }] } }));
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByTestId("equipment-card-e1");
  const list = await screen.findByTestId("equipment-unavailable");
  await waitFor(() => expect(list).not.toHaveTextContent("Tack setups"));
  expect(list).not.toHaveTextContent("Sharing a setup");
  expect(list).toHaveTextContent("Loans, check-out and returns");
  expect(list).toHaveTextContent("AI comparison");  // switched on but no provider configured: not available
});

test("with every feature on, the not-available list is gone (FF-25-R011)", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url.endsWith("/capabilities") ? { enabled: true, configured: true }
    : { records: [{ id: "e1", data: { name: "Saddle", condition: "good" } }] } }));
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByTestId("equipment-card-e1");
  await waitFor(() => expect(screen.queryByTestId("equipment-unavailable")).toBeNull());
});

test("a capability that cannot be read keeps its line (FF-25-R011)", async () => {
  api.get.mockImplementation((url) => url === "/tack-loans/capabilities" ? Promise.reject(new Error("offline"))
    : Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, configured: true }
      : { records: [{ id: "e1", data: { name: "Saddle", condition: "good" } }] } }));
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByTestId("equipment-card-e1");
  await waitFor(() => expect(screen.getByTestId("equipment-unavailable")).not.toHaveTextContent("Tack setups"));
  expect(screen.getByTestId("equipment-unavailable")).toHaveTextContent("Loans, check-out and returns");
});

test("a released action, accepted review values and a restored draft with nothing held each reload the list", async () => {
  api.get.mockResolvedValue({ data: { records: [{ id: "e2", data: { name: "Bridle", category: "tack", condition: "good" } }] } });
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByTestId("equipment-condition-e2");
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/feature-modules/equipment").length;
  const before = reads();
  await act(async () => { await mockEqOptions.onRejected(); });
  expect(reads()).toBe(before + 1);
  await act(async () => { await mockEqOptions.onReviewAccepted(); });
  expect(reads()).toBe(before + 2);
  await act(async () => { await mockEqOptions.onRestore({ baseVersion: "old", pendingCreate: { request_id: "held-1", action: "update", state: "pending" } }); });
  expect(reads()).toBe(before + 2);  // still holding an action: it is checked, not reloaded
  await act(async () => { await mockEqOptions.onRestore({ baseVersion: "old", pendingCreate: null }); });
  expect(reads()).toBe(before + 3);
});

test("an older equipment load answering last never replaces the newer list", async () => {
  api.get.mockResolvedValue({ data: { records: [{ id: "e2", data: { name: "Bridle", category: "tack", condition: "good" } }] } });
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByText("Bridle");
  const late = [];
  api.get.mockImplementation((url) => (url === "/feature-modules/equipment"
    ? new Promise((resolve) => late.push(resolve)) : Promise.resolve({ data: {} })));
  let first;
  await act(async () => { first = mockEqOptions.onRejected(); });
  let second;
  await act(async () => { second = mockEqOptions.onRejected(); });
  await waitFor(() => expect(late).toHaveLength(2));
  const list = (name) => ({ data: { records: [{ id: "e2", data: { name, category: "tack", condition: "good" } }] } });
  await act(async () => { late[1](list("Newer bridle")); await second; });
  await act(async () => { late[0](list("Older bridle")); await first; });
  expect(screen.getByText("Newer bridle")).toBeInTheDocument();
  expect(screen.queryByText("Older bridle")).not.toBeInTheDocument();
});



// Colour rule (9 Nov 2026): the current condition reads as selected, not as a faded disabled button (1.57:1),
// and people who cannot change it see no condition buttons.
test("a manager sees the current condition selected and the others as choices", async () => {
  api.get.mockResolvedValue({ data: { records: [{ id: "e2", data: { name: "Bridle", category: "tack", condition: "good" } }] } });
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByTestId("equipment-condition-e2");
  const current = screen.getByRole("button", { name: "good" });
  expect(current).toHaveAttribute("aria-pressed", "true");
  expect(current.className).toContain("bg-equine-chosen");
  expect(current.className).not.toContain("opacity-35");
  expect(screen.getByRole("button", { name: "repair" })).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByRole("button", { name: "repair" })).not.toBeDisabled();
  expect(screen.getByTestId("equipment-search")).toHaveAccessibleName("Search equipment");
});

test("someone who cannot change the condition sees no condition buttons", async () => {
  mockRole = "horse_owner";
  try {
    api.get.mockResolvedValue({ data: { records: [{ id: "e2", data: { name: "Bridle", category: "tack", condition: "good" } }] } });
    render(<MemoryRouter><Equipment /></MemoryRouter>);
    await screen.findByTestId("equipment-condition-e2");
    for (const name of ["excellent", "good", "repair", "retired"]) expect(screen.queryByRole("button", { name })).toBeNull();
  } finally {
    mockRole = "barn_manager";
  }
});

test("items read, then a refresh that fails: the items, their actions and the counts are gone, the reason is in words, and they return", async () => {
  const items = (url) => Promise.resolve({ data: url === "/feature-modules/equipment"
    ? { records: [{ id: "e1", data: { name: "Saddle", category: "tack", condition: "good" } }] } : {} });
  api.get.mockImplementation(items);
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  expect(await screen.findByTestId("equipment-card-e1")).toBeInTheDocument();
  expect(screen.getByTestId("equipment-condition-summary")).toBeInTheDocument();
  api.get.mockImplementation((url) => url === "/feature-modules/equipment"
    ? Promise.reject({ response: { status: 503, data: { detail: { code: "unavailable", message: "Equipment is briefly unavailable." } } } })
    : Promise.resolve({ data: {} }));
  await act(async () => { screen.getByTestId("equipment-refresh").click(); });
  expect(await screen.findByText("Equipment unavailable")).toBeInTheDocument();
  expect(screen.getByText("Equipment is briefly unavailable.")).toBeInTheDocument();  // a structured reason, read for its words
  expect(screen.getByTestId("equipment-load-error")).toHaveTextContent("The items, and the actions on them, are hidden until the list loads. Use Refresh to try again.");
  expect(screen.queryByTestId("equipment-card-e1")).toBeNull();
  expect(screen.queryByRole("button", { name: "Archive" })).toBeNull();
  expect(screen.queryByTestId("equipment-condition-summary")).toBeNull();  // counts from the old list would be stale
  let answer;
  api.get.mockImplementation((url) => url === "/feature-modules/equipment" ? new Promise((resolve) => { answer = resolve; }) : Promise.resolve({ data: {} }));
  await act(async () => { screen.getByTestId("equipment-refresh").click(); });
  expect(screen.queryByTestId("equipment-condition-summary")).toBeNull();  // not while the retry runs, either
  await act(async () => { answer({ data: { records: [{ id: "e1", data: { name: "Saddle", category: "tack", condition: "good" } }] } }); });
  expect(await screen.findByTestId("equipment-card-e1")).toBeInTheDocument();
  expect(screen.getByTestId("equipment-condition-summary")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Archive" })).toBeEnabled();
  expect(screen.queryByTestId("equipment-load-error")).toBeNull();
});
