import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingPlans from "./TrainingPlans";
import { api } from "../lib/api";

let mockUser = { id: "trainer_1", role: "trainer" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (v) => String(v) }));
jest.mock("../components/QuickAddSheet", () => () => null);

const plan = (id, trainer, extra = {}) => ({ id, data: { horse_name: `Horse ${id}`, goal: "Goal", status: "active", trainer_user_id: trainer, plan_notes: `Notes ${id}` }, ...extra });

function mockLoad(records) {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("training-plans") ? { records } : url === "/horses" ? [] : [] }));
}

beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "trainer_1", role: "trainer" }; });

// Founder, 26 Oct 2026: the plan's trainer decides whether owners see the notes; private by default.
test("a trainer shares their own plan's notes; another trainer's plan shows its state only", async () => {
  mockLoad([plan("a", "trainer_1"), plan("b", "trainer_2", { notes_owner_visible: true })]);
  api.put.mockResolvedValue({ data: { id: "a", notes_owner_visible: true } });
  render(<TrainingPlans />);
  const mine = await screen.findByTestId("training-plan-notes-visibility-a");
  expect(mine).toHaveTextContent("Notes private");
  const theirs = screen.getByTestId("training-plan-notes-visibility-b");
  expect(theirs).toHaveTextContent("Notes shared with owners");
  expect(theirs.querySelector("button")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Share with owners" }));
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  const [url, body] = api.put.mock.calls[0];
  expect(url).toBe("/training-plans/a/note-visibility");
  expect(body).toMatchObject({ visible: true, expected_visible: false });
  expect(await screen.findByText("Notes shared with owners", { selector: "[data-testid='training-plan-notes-visibility-a'] span" })).toBeInTheDocument();
});

test("barn management may change any plan's choice", async () => {
  mockUser = { id: "m1", role: "barn_manager" };
  mockLoad([plan("b", "trainer_2", { notes_owner_visible: true })]);
  render(<TrainingPlans />);
  expect(await screen.findByRole("button", { name: "Keep private" })).toBeInTheDocument();
});
