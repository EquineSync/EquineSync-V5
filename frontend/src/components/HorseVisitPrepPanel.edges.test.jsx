// FF-26-R004, the horse's side: recording a task that was already recorded. The server takes a second record only
// when it carries the time of the record it replaces (core/provider_visit_prep.record: expected_recorded_at must equal
// the item's recorded_at, or it answers 409), so the panel sends the time it last saw.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import HorseVisitPrepPanel from "./HorseVisitPrepPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
// A manager of the horse's barn: one of the people the server lets record a task (_still_connected).
let mockUser = { id: "u1", role: "barn_manager", barn_id: "b1" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const SEEN = "2026-12-14T07:05:00+00:00";
const first = { key: "t1", label: "Bring him in from the field", assignee_user_id: "u1", outcome: "done", note: "In at 7",
  recorded_by: "u1", recorded_at: SEEN, history: [] };
const list = (task) => ({
  id: "vp1", template_name: "Farrier visit", horse_id: "h1", horse_name: "Comet", barn_id: "b1", day: "2026-12-14",
  status: "open", created_at: "2026-12-10T09:00:00+00:00", label: "Visit prep",
  professional: { user_id: "p1", name: "Pat Farrier" },
  tasks: [task], readiness: [], reminders: [],
});
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u1", role: "barn_manager", barn_id: "b1" };
});

test("changing a task already recorded sends the time of that record, so the server takes the change", async () => {
  api.get.mockResolvedValue({ data: { items: [list(first)] } });
  const changed = { ...first, outcome: "not_needed", note: null, recorded_at: "2026-12-14T08:00:00+00:00",
    history: [{ outcome: "done", note: "In at 7", recorded_by: "u1", recorded_at: SEEN }] };
  // The server's own check: a second record must name the record it replaces.
  api.post.mockImplementation((url, body) => (body.expected_recorded_at === SEEN
    ? Promise.resolve({ data: list(changed) })
    : Promise.reject(refused(409, "This item was already recorded. Reload it and try again."))));
  render(<HorseVisitPrepPanel horseId="h1" />);
  const open = await screen.findByTestId("horse-visit-prep-record-vp1-t1-open");
  expect(open).toHaveTextContent("Change");
  fireEvent.click(open);
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Not needed"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/visit-prep/vp1/items/t1",
    { value: "not_needed", note: null, expected_recorded_at: SEEN }, {}));
  await waitFor(() => expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("Task · Assigned to you · Not needed, recorded"));
  expect(screen.queryByRole("alert")).toBeNull();
});
