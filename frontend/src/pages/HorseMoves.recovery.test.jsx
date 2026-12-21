// FF-39-R001/R002: once a move action is recorded, nothing it sent is left behind as an unsent draft. The page runs on
// the real editor hooks; only the encrypted store is a stand-in, so what it last kept is what the next visit reopens.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import { api } from "../lib/api";
import HorseMoves from "./HorseMoves";

const mockKept = new Map(), mockWrites = [];
const mockPause = () => new Promise((done) => setTimeout(done, 5));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("../lib/protectedDraftJournal", () => ({
  recoveryError: () => "Recovery unavailable",
  ProtectedDraftSession: class {
    constructor(options) { this.options = options; }
    async open(context) {
      this.id = `${context.adapter}:${context.subject_id}`; this.key = {};
      this.options.onState({ status: "ready" });
      const value = mockKept.get(this.id);
      return value ? { restored: true, value: JSON.parse(value) } : { restored: false };
    }
    // As the real store: the newest value wins, and saving it takes time (encryption, then the device's database).
    async write(value) { this.latest = value; mockKept.set(this.id, JSON.stringify(value)); mockWrites.push([this.id, value.pendingCreate?.state || null]); await mockPause(); }
    async flush() { await mockPause(); return true; }
    async synchronize() { this.record = { acknowledged: true }; return true; }
    async complete() { mockKept.delete(this.id); return true; }
    async discard() { mockKept.delete(this.id); return true; }
    async seal() { this.locked = true; this.key = null; return true; }
    async mirror() {} async retryMirror() {} state(status) { this.options.onState({ status }); }
  },
}));

let moves;
const settle = () => act(async () => { await new Promise((done) => setTimeout(done, 50)); });
function LeaveButton({ onLeft }) {
  const { requestLeave } = useInputRecovery();
  return <button type="button" onClick={() => requestLeave(async () => { onLeft(); return true; })}>Leave page</button>;
}
const show = (onLeft = () => {}) => render(<MemoryRouter><InputRecoveryProvider><LeaveButton onLeft={onLeft} /><HorseMoves /></InputRecoveryProvider></MemoryRouter>);

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  mockKept.clear(); mockWrites.length = 0; moves = [];
  api.get.mockReset(); api.post.mockReset();
  api.get.mockImplementation(async (url) => ({ data: url === "/horse-moves" ? moves : url === "/horses" ? [{ id: "h1", name: "Bella" }]
    : url === "/horse-moves/trainers" ? [{ id: "t2", full_name: "Blake", current: false }]
    : url.startsWith("/editor-sources/") ? { source_version: "source-1" } : [] }));
  api.post.mockImplementation(async (path, body) => {
    const [, , adapter, action] = path.split("/");
    moves = moves.map((m) => ({ ...m, status: "completed", can_answer: false }));
    return { data: { state: "completed", adapter, action, request_id: body.request_id, result: { id: "m1" } } };
  });
  jest.spyOn(window, "confirm").mockReturnValue(true);
});

test("after a move is started, leaving asks nothing and the next visit reopens an empty form", async () => {
  const left = jest.fn();
  const view = show(left);
  await screen.findByRole("option", { name: "Bella" });
  await settle();
  await userEvent.selectOptions(screen.getByTestId("horse-moves-kind"), "trainer");
  await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"), "h1");
  await screen.findByRole("option", { name: "Blake" });
  await userEvent.selectOptions(screen.getByTestId("horse-moves-trainer"), "t2");
  await userEvent.click(screen.getByTestId("horse-moves-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await settle();
  await userEvent.click(screen.getByText("Leave page"));
  await settle();
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(left).toHaveBeenCalledTimes(1);
  view.unmount();
  show();
  await screen.findByRole("option", { name: "Bella" });
  await settle();
  expect(screen.getByTestId("horse-moves-kind")).toHaveValue("facility");
  expect(screen.queryByText(/restored/i)).not.toBeInTheDocument();
});

test("after a move is agreed, its row in Moves holds no action still to check", async () => {
  moves = [{ id: "m1", kind: "trainer", status: "awaiting_new_trainer", horse_name: "Bella", to_trainer_name: "Blake", initiated_by_name: "Morgan", created_at: "2026-10-05T10:00:00Z", can_answer: true }];
  show();
  await userEvent.click(await screen.findByTestId("horse-move-approve-m1").then(async (button) => { await waitFor(() => expect(button).toBeEnabled()); return button; }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await settle(); await settle();
  expect(screen.queryByTestId("horse-moves-waiting")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /check saved action/i })).not.toBeInTheDocument();
  expect(mockKept.get("care_editor_horse_move_action:m1") || "").not.toContain('"state":"unknown"');
  // Once the copy says the action is settled, no later save takes it back.
  const states = mockWrites.filter(([id]) => id.includes("horse_move_action")).map(([, state]) => state);
  expect(states.slice(states.indexOf(null) + 1 || states.length)).not.toContain("unknown");
});
