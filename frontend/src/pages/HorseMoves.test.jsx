// FD-2026-10-05-49: moving a horse to a new barn or a new trainer.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import HorseMoves from "./HorseMoves";

const horses = [{ id: "h1", name: "Bella" }];
const wire = (moves = [], extra = {}) => api.get.mockImplementation((url) => Promise.resolve({ data:
  url === "/horse-moves" ? moves : url === "/horses" ? horses
  : url === "/horse-moves/barns" ? [{ id: "b2", name: "Birch Stables" }]
  : url === "/horse-moves/trainers" ? [{ id: "t1", full_name: "Avery", current: true }, { id: "t2", full_name: "Blake", current: false }]
  : extra[url] || [] }));

beforeEach(() => { api.post.mockReset(); api.post.mockResolvedValue({ data: {} }); api.get.mockReset(); });

test("a move to a new barn: pick the horse, find the barn, start", async () => {
  wire();
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  await screen.findByRole("option", { name: "Bella" });
  await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"), "h1");
  expect(screen.getByTestId("horse-moves-submit")).toBeDisabled();
  await userEvent.type(screen.getByTestId("horse-moves-query"), "birch");
  await userEvent.click(screen.getByTestId("horse-moves-search"));
  await userEvent.click(await screen.findByRole("radio"));
  await userEvent.click(screen.getByTestId("horse-moves-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-moves/facility", { horse_id: "h1", destination_barn_id: "b2", note: null }));
});

test("a move to a new trainer offers every trainer but the current one", async () => {
  wire();
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  await screen.findByRole("option", { name: "Bella" });
  await userEvent.selectOptions(screen.getByTestId("horse-moves-kind"), "trainer");
  await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"), "h1");
  await screen.findByRole("option", { name: "Blake" });
  expect(screen.queryByRole("option", { name: "Avery" })).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByTestId("horse-moves-trainer"), "t2");
  await userEvent.click(screen.getByTestId("horse-moves-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-moves/trainer", { horse_id: "h1", new_trainer_user_id: "t2", note: null }));
});

test("a move waiting on me is shown first; a completed one says what happened to the owner's account", async () => {
  wire([
    { id: "m1", kind: "facility", status: "awaiting_destination", horse_name: "Bella", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-05T10:00:00Z", can_answer: true },
    { id: "m2", kind: "facility", status: "completed", horse_name: "Duke", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-04T10:00:00Z", owner_account_outcome: "stays_other_horses", can_delete_retained: true },
  ]);
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  expect(await screen.findByTestId("horse-moves-waiting")).toHaveTextContent("Bella");
  expect(screen.getByTestId("horse-move-owner-m2")).toHaveTextContent("another horse still at the old barn");
  await userEvent.click(screen.getByTestId("horse-move-approve-m1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-moves/m1/approve", {}));
  await userEvent.click(screen.getByTestId("horse-move-delete-m2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-moves/m2/delete-retained", {}));
});

test("a trainer who no longer has the horse can delete their own training records", async () => {
  wire([{ id: "m3", kind: "trainer", status: "completed", horse_name: "Bella", to_trainer_name: "Blake", from_trainer_name: "Avery", initiated_by_name: "Morgan", created_at: "2026-10-05T10:00:00Z", can_delete_own_training: true }]);
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-move-delete-training-m3"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horse-moves/m3/delete-my-training", {}));
  expect(screen.queryByTestId("horse-move-delete-m3")).not.toBeInTheDocument();
});

