// FF-39-R001/R002: once a move action is recorded, nothing it sent is left behind as an unsent draft. The page runs on
// the real editor hooks; only the encrypted store is a stand-in, so what it last kept is what the next visit reopens.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import { api } from "../lib/api";
import { emptyStore, kept, settle, writes } from "../testSupport/keptDraftStore";
import HorseMoves from "./HorseMoves";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("../lib/protectedDraftJournal", () => require("../testSupport/keptDraftStore").journal);

let moves;
function LeaveButton({ onLeft }) {
  const { requestLeave } = useInputRecovery();
  return <button type="button" onClick={() => requestLeave(async () => { onLeft(); return true; })}>Leave page</button>;
}
const show = (onLeft = () => {}) => render(<MemoryRouter><InputRecoveryProvider><LeaveButton onLeft={onLeft} /><HorseMoves /></InputRecoveryProvider></MemoryRouter>);

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  emptyStore(); moves = [];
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
  expect(kept.size).toBe(0);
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
  expect(kept.size).toBe(0);
  expect(writes.map(([, state]) => state)).toEqual(["unknown"]);   // held while it was sent, and never written again
});

test("a move settled through Check saved action is cleared the same way", async () => {
  api.post.mockRejectedValue(new Error("lost answer"));
  const view = show();
  await screen.findByRole("option", { name: "Bella" }); await settle();
  await userEvent.selectOptions(screen.getByTestId("horse-moves-kind"), "trainer");
  await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"), "h1");
  await userEvent.selectOptions(await screen.findByTestId("horse-moves-trainer").then(async (box) => { await screen.findByRole("option", { name: "Blake" }); return box; }), "t2");
  await userEvent.click(screen.getByTestId("horse-moves-submit"));
  const check = await screen.findByRole("button", { name: /check saved action/i });
  const reads = api.get.getMockImplementation();
  api.get.mockImplementation(async (url, config) => { const receipt = /editor-commands\/([^/]+)\/([^/]+)\/([^/]+)$/.exec(url);
    return receipt ? { data: { state: "completed", adapter: receipt[1], action: receipt[2], request_id: receipt[3], result: { id: "m1" } } } : reads(url, config); });
  await userEvent.click(check); await settle();
  expect(screen.getByTestId("horse-moves-horse")).toHaveValue("");
  expect(screen.getByTestId("horse-moves-kind")).toHaveValue("facility");
  expect(kept.size).toBe(0);
  view.unmount();
});
