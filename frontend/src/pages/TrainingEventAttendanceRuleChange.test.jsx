import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "local" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));

test("FF-17-R009 saving a whole-event rule clears the selected rider and requires a fresh decision before recording attendance", async () => {
  const base = "/training-events/spring";
  const event = { id: "spring", can_manage: true, title: "Spring clinic", status: "closed",
    entries: [{ id: "e1", rider_id: "r1", rider_name: "Casey", state: "entered" }] };
  const bySection = { event_id: event.id, version: 1, attendance_rule: "sections", agreements: {},
    sections: [{ key: "arrival", title: "Arrival", enabled: true, items: [] }] };
  const whole = { ...bySection, version: 2, attendance_rule: "whole_event" };
  const reads = { [base]: event, [base + "/duties"]: bySection, "/training-events/capabilities": { available: true }, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async url => ({ data: reads[url] }));
  api.put.mockResolvedValue({ data: whole });
  api.post.mockResolvedValue({ data: { ...whole, version: 3, agreements: { r1: { scope: "whole_event", sections: [] } } } });
  render(<MemoryRouter initialEntries={[base + "/duties"]}><Routes>
    <Route path="/training-events/:eventId/duties" element={<TrainingEventDutiesResults section="duties" />} />
  </Routes></MemoryRouter>);
  fireEvent.change(await screen.findByLabelText("Rider attending"), { target: { value: "r1" } });
  fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Arrival" }));
  fireEvent.click(screen.getByRole("button", { name: "Edit duty plan" }));
  fireEvent.change(screen.getByLabelText("Attendance rule"), { target: { value: "whole_event" } });
  fireEvent.click(screen.getByRole("button", { name: "Save duty plan" }));
  await waitFor(() => expect(screen.queryByText("Duty plan saved.")).toHaveFocus());
  expect(screen.queryByLabelText("Agreed attendance")?.value).toBe("whole_event");
  expect(screen.queryByLabelText("Rider attending")?.value).toBe("");
  expect(screen.queryByText("The attendance rule changed; choose again.")).not.toBeNull();
  const record = screen.getByRole("button", { name: "Record attendance" });
  expect(record.disabled).toBe(true);
  fireEvent.click(record);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Rider attending"), { target: { value: "r1" } });
  fireEvent.click(screen.getByRole("button", { name: "Record attendance" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0].slice(0,2)).toEqual([base + "/duties/attendance", {
    version: 2, rider_id: "r1", scope: "whole_event", request_id: expect.any(String) }]);
  expect(screen.queryByRole("checkbox", { name: "Arrival" })).toBeNull();
  await waitFor(() => expect(screen.queryByText("Attendance recorded.")).toHaveFocus());
});

test("FF-17-R009 restoring the sections rule cannot restore a rider or sections from the abandoned draft", () => {
  const { Attendance } = require("../components/EventDutyPlan");
  const event = { entries: [{ id: "entry", rider_id: "r1", rider_name: "Casey", state: "entered" }] };
  const section = { key: "arrival", title: "Arrival", enabled: true, items: [] };
  const write = jest.fn();
  const draw = (rule, version) => <Attendance event={event} write={write}
    data={{ attendance_rule: rule, version, agreements: {}, sections: [section] }} />;
  const page = render(draw("sections", 1));
  expect(screen.queryByText("The attendance rule changed; choose again.")).toBeNull();
  fireEvent.change(screen.getByLabelText("Rider attending"), { target: { value: "r1" } });
  fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Arrival" }));
  page.rerender(draw("whole_event", 2));
  page.rerender(draw("sections", 3));
  expect(screen.queryByLabelText("Rider attending")?.value).toBe("");
  expect(screen.queryByLabelText("Agreed attendance")?.value).toBe("whole_event");
  fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
  expect(screen.queryByRole("checkbox", { name: "Arrival" })?.checked).toBe(false);
  expect(screen.getByRole("button", { name: "Record attendance" }).disabled).toBe(true);
  expect(write).not.toHaveBeenCalled();
});
