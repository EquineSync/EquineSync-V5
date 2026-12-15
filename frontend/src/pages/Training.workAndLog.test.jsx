import React from "react";
import { webcrypto } from "crypto";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Training from "./Training";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "coach", role: "trainer", barn_id: "barn" } }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
}));

beforeAll(() => {
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
});

test("completed program work remains visible beside an empty ordinary training log that opens its log-entry form", async () => {
  const date = "2026-11-23";
  const work = {
    id: "session-2", date, slot: 2, horse_id: "aspen", trainer_user_id: "coach", version: 3,
    planned_category: "ride", state: "completed", completion: { performer_user_id: "coach", notes_pending: true,
      segments: [{ category: "groundwork", measured_minutes: 12 }] },
  };
  api.get.mockImplementation(async url => {
    if (url === "/training") return { data: [] };
    if (url === "/horses") return { data: [{ id: "aspen", name: "Aspen" }] };
    if (url === "/training-programs") return { data: { items: [] } };
    if (url === "/training/loggable-horses") return { data: { date, restricted: false, horse_ids: null } };
    if (url === "/training-work/queue") return { data: {
      date, open: [], outside_enrollment: [], settled_for_this_day: [work], truncated: false,
    } };
    return { data: { items: [] } };
  });
  render(<MemoryRouter><Training /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Training work" }));
  const settled = within(await screen.findByRole("region", { name: "Settled for this day" }));
  expect(settled.getByText("Completed")).toBeVisible();
  expect(settled.getByRole("button", { name: "Review session for Aspen, 2026-11-23, slot 2" })).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/training", expect.anything());

  const emptyLogMessage = screen.queryByText("No training log entries");
  const addFirstEntry = screen.getByTestId("training-empty-add");
  fireEvent.click(addFirstEntry);
  const sheet = within(await screen.findByTestId("training-add-sheet"));
  expect(sheet.getByRole("heading", { name: "Log training session" })).toBeVisible();
  expect(sheet.getByRole("button", { name: "Save session" })).toBeVisible();
  expect(api.post.mock.calls.some(([url]) => url === "/training")).toBe(false);
  expect(emptyLogMessage).toBeInTheDocument();
  expect(addFirstEntry).toHaveAccessibleName("Add first log entry");
});
