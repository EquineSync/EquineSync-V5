import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const base = "/training-events/spring";
const attendance = base + "/duties/attendance";
const riderId = "second-rider";
const accepted = { scope: "whole_event", sections: [] };
const label = "Rider 2 of 2";

function open(name, feeBacked = false) {
  const entries = ["first-rider", riderId].map(id => ({ id: "entry-" + id, rider_id: id, rider_name: name, state: "entered" }));
  const duties = { event_id: "spring", version: 4, attendance_rule: "whole_event", sections: [],
    fee_terms: feeBacked ? { reference: "Local chores", version: 1 } : null,
    agreements: feeBacked ? { [riderId]: { ...accepted, fee_terms_version: 1 } } : {} };
  const reads = { [base]: { id: "spring", title: "Spring show", can_manage: true, status: "closed", entries },
    [base + "/duties"]: duties, "/training-events/capabilities": { available: true }, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async path => {
    if (!(path in reads)) throw Error("Unexpected read " + path);
    return { data: reads[path] };
  });
  render(<MemoryRouter initialEntries={[base + "/duties"]}><Routes>
    <Route path="/training-events/:eventId/duties" element={<TrainingEventDutiesResults section="duties" />} />
  </Routes></MemoryRouter>);
  return duties;
}
beforeEach(() => jest.resetAllMocks());

test.each([null, "", "   "])("FF-17-R009 staff can withdraw the second known roster rider after recording attendance under a missing name (%p)", async name => {
  const duties = open(name);
  api.post.mockResolvedValueOnce({ data: { ...duties, version: 5, agreements: { [riderId]: accepted } } })
    .mockResolvedValueOnce({ data: { ...duties, version: 6 } });
  const select = await screen.findByLabelText("Rider attending");
  expect(Array.from(select.options, option => option.textContent)).toEqual(["Choose rider", "Rider 1 of 2", label]);
  fireEvent.change(select, { target: { value: within(select).getByRole("option", { name: label }).value } });
  fireEvent.click(screen.getByRole("button", { name: "Record attendance" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Attendance recorded."));
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [attendance, { version: 4, rider_id: riderId, scope: "whole_event", request_id: expect.any(String) }],
  ]);
  const agreement = screen.getByRole("listitem");
  expect(agreement.textContent).toContain(label + " · whole event");
  const withdraw = within(agreement).queryByRole("button", { name: "Withdraw agreement for " + label });
  expect(withdraw).not.toBeNull();
  fireEvent.click(withdraw);
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Attendance withdrawn."));
  expect(api.post.mock.calls.slice(1).map(([url, body]) => [url, body])).toEqual([
    [attendance, { version: 5, rider_id: riderId, scope: "withdrawn", request_id: expect.any(String) }],
  ]);
  expect(screen.queryByText("No attendance agreements are recorded.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: /^Withdraw agreement/ })).toBeNull();
});

test("FF-17-R009 a fee-backed agreement for a known whitespace-name rider warns staff before withdrawing that agreement", async () => {
  const duties = open("   ", true);
  api.post.mockResolvedValueOnce({ data: { ...duties, version: 5, agreements: {} } });
  await screen.findByText(/Agreed terms version 1/);
  expect(screen.queryByText("Staff cannot record this agreement again after withdrawal.")).not.toBeNull();
  const withdraw = screen.queryByRole("button", { name: "Withdraw agreement for " + label });
  expect(withdraw).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Record attendance" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(withdraw);
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Attendance withdrawn."));
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [attendance, { version: 4, rider_id: riderId, scope: "withdrawn", request_id: expect.any(String) }],
  ]);
  expect(screen.queryByText("No attendance agreements are recorded.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Record attendance" })).toBeNull();
});
