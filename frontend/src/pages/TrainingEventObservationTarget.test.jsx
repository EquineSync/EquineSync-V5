import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventTravel from "./TrainingEventTravel";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "local" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const base = "/training-events/show-one";
const first = { id: "obs-a", kind: "unloaded", horse_id: "h2", at: "2026-12-01T07:25", note: "First bay" };
const second = { id: "obs-b", kind: "unloaded", horse_id: "h2", at: "2026-12-01T08:40", note: "Second bay" };
const event = { id: "show-one", title: "Winter show", status: "closed", can_manage: true,
  entries: ["h1", "h2"].map((id,i) => ({ id: "e"+i, state: "entered", rider_id: "r" + i, horse_id: id, horse_name: "Horse " + (i+1) })) };
const trip = { id: "morning", version: 3, label: "Morning trailer", kind: "trailer", direction: "to_event",
  load: [{ horse_id: "h1", order: 1 }, { horse_id: "h2", order: 2 }], checklist: [], observations: [first,second],
  status: { departed: true, arrived: true, horses_loaded: ["h1"] } };
const view = { event_id: event.id, trips: [trip], flags: [], stabling: [] };

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async url => {
    if (url === "/training-events/capabilities") return { data: { available: true } };
    if (url === base) return { data: event };
    if (url === base + "/logistics") return { data: view };
    if (url === "/staff-portal/staff-directory") return { data: { items: [] } };
    throw Error("Unexpected read");
  });
  api.post.mockResolvedValue({ data: view });
});
function show() {
  render(<MemoryRouter initialEntries={[base + "/transport"]}><Routes>
    <Route path="/training-events/:eventId/transport" element={<TrainingEventTravel section="transport" />} />
  </Routes></MemoryRouter>);
}
const correct = o => "Correct " + o.kind + " at " + o.at.replace("T", " ");
test.each(["new", "another correction"])("FF-17-R004 choosing a correction after %s resets the whole observation to its chosen target", async start => {
  show();
  await screen.findByRole("heading", { name: "Morning trailer" });
  expect(screen.queryByText("Departure recorded")).not.toBeNull();
  expect(screen.queryByText("Arrival recorded")).not.toBeNull();
  if (start === "new") {
    fireEvent.click(await screen.findByRole("button", { name: "Record observation for Morning trailer" }));
    fireEvent.change(screen.getByLabelText("Observation"), { target: { value: "arrived" } });
    fireEvent.change(screen.getByLabelText("Observed at (barn time)"), { target: { value: "2026-12-01T12:12" } });
    fireEvent.change(screen.getByLabelText("Observation note"), { target: { value: "Unsaved new observation" } });
  } else {
    fireEvent.click(await screen.findByRole("button", { name: correct(first) }));
    fireEvent.change(screen.getByLabelText("Observed at (barn time)"), { target: { value: "2026-12-01T07:30" } });
    fireEvent.change(screen.getByLabelText("Reason for correction"), { target: { value: "First correction draft" } });
    fireEvent.click(screen.getByLabelText("Retract this observation"));
  }
  const switchTarget = screen.queryByRole("button", { name: correct(second) });
  expect(switchTarget?.disabled).toBe(true);
  fireEvent.click(switchTarget);
  expect(screen.queryByLabelText("Observed at (barn time)")?.value).toBe(start === "new" ? "2026-12-01T12:12" : "2026-12-01T07:30");
  fireEvent.click(screen.getByRole("button", { name: "Cancel edit" }));
  fireEvent.click(screen.getByRole("button", { name: correct(second) }));
  expect(screen.queryByLabelText("Observation")?.value).toBe("unloaded");
  expect(screen.queryByLabelText("Observed horse")?.value).toBe("h2");
  expect(screen.queryByLabelText("Observed at (barn time)")?.value).toBe("2026-12-01T08:40");
  expect(screen.queryByLabelText("Reason for correction")?.value).toBe("");
  expect(screen.queryByLabelText("Retract this observation")?.checked).toBe(false);
  fireEvent.change(screen.getByLabelText("Reason for correction"), { target: { value: "Confirmed against second bay" } });
  fireEvent.click(screen.getByRole("button", { name: "Save observation" }));
  await waitFor(() => expect(screen.queryByText("Observation saved.")).toHaveFocus());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/trips/morning/observations", {
    version: 3, kind: "unloaded", horse_id: "h2", at: "2026-12-01T08:40", note: "Confirmed against second bay",
    corrects_observation_id: "obs-b", retract: false, request_id: expect.stringMatching(/^[a-zA-Z0-9_-]{6,128}$/) }]);
});
