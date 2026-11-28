import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff", role: "trainer", barn_id: "local" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const base = "/training-events/spring";
const entered = { id: "e1", state: "entered", horse_name: "Raven", horse_id: "h1", rider_name: "Casey", rider_id: "r1" };
const event = { id: "spring", title: "Spring show", can_manage: true, entries: [entered,
  { ...entered, id: "e2", horse_name: "Misty", horse_id: "h2" }] };
const result = { entry_id: "e1", version: 1, rider_name: null, horse_name: null, division: null,
  result: { outcome: "completed", source: { kind: "trainer_observed", reference: "Judge's sheet" } } };
const section = { key: "packing", title: "Packing", enabled: true, items: [] };
function openScreen(page, rule = "whole_event") {
  const duties = { event_id: event.id, version: 2, attendance_rule: rule, agreements: {}, sections: [section] };
  const answers = { "/training-events/capabilities": { available: true, results: true }, [base]: event,
    [base + "/duties"]: duties, [base + "/results"]: { event_id: event.id, results: [result] }, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async url => ({ data: answers[url] }));
  api.post.mockResolvedValue({ data: { ...duties, version: 3 } });
  render(<MemoryRouter initialEntries={[base + "/" + page]}><Routes>
    <Route path={"/training-events/:eventId/" + page} element={<TrainingEventDutiesResults section={page} />} />
  </Routes></MemoryRouter>);
}
beforeEach(() => jest.clearAllMocks());

test("FF-17-R011 an actual result keeps the names its own view withheld while a new record uses its entry", async () => {
  openScreen("results");
  await screen.findByText("Judge's sheet");
  expect(screen.queryAllByText(/Raven/)).toHaveLength(0);
  expect(screen.queryByRole("heading", { name: /Casey · Misty/ })).not.toBeNull();
  expect(screen.queryByRole("heading", { name: "Rider" })).not.toBeNull();
});

test.each(["whole_event", "sections"])("FF-17-R009 attendance for the %s rule offers only agreements that cover a duty", async rule => {
  openScreen("duties", rule);
  fireEvent.change(await screen.findByLabelText("Rider attending"), { target: { value: "r1" } });
  expect(screen.queryByRole("option", { name: "Whole event" })?.value).toBe("whole_event");
  const partial = screen.queryByRole("option", { name: "Selected sections" });
  if (rule === "sections") {
    expect(partial?.value).toBe("sections");
    fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Packing" }));
  } else expect(partial).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Record attendance" }));
  await waitFor(() => expect(screen.queryByText("Attendance recorded.")).toHaveFocus());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/attendance", {
    version: 2, rider_id: "r1", request_id: expect.any(String), scope: rule, ...(rule === "sections" ? { sections: ["packing"] } : {}) }]);
});
