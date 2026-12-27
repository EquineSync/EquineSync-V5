// Equipment with the real workspace editor and the real Loans card. Found on staging, 9 Dec 2026 (B24/B26 re-check): an
// item's refused action was explained only at the top of the page, out of sight from the item, and the Loans card kept
// its first reading, so a new item could not be lent and an item someone had just borrowed still looked free.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager", barn_id: "barn" } }) }));
let mockAdded, mockDraft;
jest.mock("../components/QuickAddSheet", () => (props) => { mockAdded = props.onCreated; return null; });
const mockDraftResult = { status: "account", ready: true, preserve: async () => true, complete: async () => true };  // stable
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (o) => { mockDraft = o; return mockDraftResult; } }));
import { api } from "../lib/api";
import Equipment from "./Equipment";

const OUT = "This item is out on loan. Record its return before archiving it.";
const row = (id, name) => ({ id, data: { name, category: "tack", condition: "good" } });
const lendable = (id, name, more = {}) => ({ item_id: id, item_name: name, ownership: "barn", owner: null, custodians: [], loanable: true,
  version: 1, may_edit: true, may_lend: true, active_loan: null, ...more });
const loan = { id: "l1", item_id: "e1", item_name: "Saddle", holder: { name: "Rae" }, lender: { name: "Mo" },
  checked_out_at: "2026-12-09T10:00:00+00:00", state: "out", may_record_return: true };
let server;
const body = (url, sent, more) => ({ data: { request_id: sent.request_id, adapter: "workspace_module", action: url.split("/").pop(), ...more } });

beforeEach(() => {
  jest.clearAllMocks(); mockAdded = undefined;
  server = { records: [row("e1", "Saddle"), row("e2", "Bridle")], items: [lendable("e1", "Saddle"), lendable("e2", "Bridle")], loans: [] };
  api.get.mockImplementation(async (url) => ({ data:
    url === "/editor-sources/workspace_module" ? { source_version: "v1" }
    : url === "/feature-modules/equipment" ? { records: server.records }
    : url === "/tack-loans/capabilities" ? { enabled: true, return_conditions: ["as_lent"], unavailable: {} }
    : url === "/tack-loans/items" ? server.items : url === "/tack-loans" ? server.loans
    : url === "/tack-loans/members" || url === "/equipment-ownership/unresolved" ? [] : {} }));
  api.post.mockImplementation(async (url, sent) => body(url, sent, { state: "completed", result: { id: sent.data.target_id, ok: true } }));
});
const open = async () => {
  render(<MemoryRouter><Equipment /></MemoryRouter>);
  await screen.findByTestId("equipment-card-e1"); await screen.findByTestId("tack-loan-items");
  await waitFor(() => expect(button("e1", "Archive")).toBeEnabled());
};
const card = (id) => screen.getByTestId(`equipment-card-${id}`);
const button = (id, name) => within(card(id)).getByRole("button", { name });
const loanItems = () => screen.getByTestId("tack-loan-items");

test("an archive refused because the item is out on loan says so on that item, and the Loans card shows the loan", async () => {
  await open();
  api.post.mockImplementation(async (url, sent) => {
    server.loans = [loan]; server.items = [lendable("e1", "Saddle", { active_loan: "l1", may_lend: false }), server.items[1]];
    return body(url, sent, { state: "rejected", rejection_code: "module_action_not_applied", requires_source_review: true, message: OUT });
  });
  fireEvent.click(button("e1", "Archive"));
  expect(await screen.findByTestId("equipment-refused-e1")).toHaveTextContent(OUT);
  expect(card("e1")).toContainElement(screen.getByTestId("equipment-refused-e1"));
  expect(card("e2")).not.toHaveTextContent(OUT);
  expect(await screen.findByTestId("tack-loan-l1")).toHaveTextContent("Saddle");
});

test("a change refused before anything was sent says so on that item, until the next action", async () => {
  await open();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "editor_command_rejected", message: "The module changed." } } } });
  fireEvent.click(button("e2", "repair"));
  expect(await screen.findByTestId("equipment-refused-e2")).toHaveTextContent("The module changed.");
  expect(card("e1")).not.toHaveTextContent("The module changed.");
  await waitFor(() => expect(button("e1", "repair")).toBeEnabled());
  fireEvent.click(button("e1", "repair"));
  await waitFor(() => expect(screen.queryByText("The module changed.")).toBeNull());
  expect(screen.queryByTestId("equipment-refused-e1")).toBeNull();
});

test("an action whose answer was lost says on its item that it is not confirmed", async () => {
  await open();
  api.post.mockRejectedValueOnce(new Error("Lost response"));
  fireEvent.click(button("e1", "Archive"));
  expect(await screen.findByTestId("equipment-refused-e1")).toHaveTextContent("Lost response");
  expect(screen.getByRole("button", { name: "Check saved action" })).toBeEnabled();
});

test("an item added on the page is offered in the Loans card without a reload, and Refresh reads the loans too", async () => {
  await open();
  expect(loanItems()).not.toHaveTextContent("Blanket");
  server.records = [...server.records, row("e3", "Blanket")]; server.items = [...server.items, lendable("e3", "Blanket")];
  await act(async () => { await mockAdded(); });
  await waitFor(() => expect(loanItems()).toHaveTextContent("Blanket"));
  server.loans = [loan];   // someone else lent the saddle
  fireEvent.click(screen.getByTestId("equipment-refresh"));
  expect(await screen.findByTestId("tack-loan-l1")).toHaveTextContent("Rae");
});

test("an archived item leaves the Loans card, also when the archive is confirmed only later", async () => {
  await open();
  api.post.mockRejectedValueOnce(new Error("Lost response"));
  fireEvent.click(button("e1", "Archive"));
  const check = await screen.findByRole("button", { name: "Check saved action" });
  const held = mockDraft.value.pendingCreate.request_id; const rest = api.get.getMockImplementation();
  api.get.mockImplementation(async (url, config) => (url === `/editor-commands/workspace_module/archive/${held}`
    ? { data: { state: "completed", adapter: "workspace_module", action: "archive", request_id: held, result: { id: "e1", ok: true } } } : rest(url, config)));
  server.records = [server.records[1]]; server.items = [server.items[1]];
  fireEvent.click(check);
  await waitFor(() => expect(screen.queryByTestId("equipment-card-e1")).toBeNull());
  await waitFor(() => expect(loanItems()).not.toHaveTextContent("Saddle"));
  expect(loanItems()).toHaveTextContent("Bridle");
  expect(screen.queryByTestId(/equipment-refused/)).toBeNull();
});

test("opening the page reads the loans once", async () => {
  await open();
  await waitFor(() => expect(button("e2", "Archive")).toBeEnabled());
  expect(api.get.mock.calls.filter(([url]) => url === "/tack-loans/items")).toHaveLength(1);
});
