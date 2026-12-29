import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));

const base = "/training-events/spring";
const entry = { id: "entry", state: "entered", rider_name: "Casey", rider_id: "r1" };
const event = { id: "spring", title: "Spring clinic", status: "closed", can_manage: true, entries: [entry] };
const feeTerms = { reference: "Show chores agreement", version: 2 };
const accepted = { scope: "whole_event", sections: [], fee_terms_version: 2 };

function open(section, view) {
  const reads = { "/training-events/capabilities": { available: true, results: true },
    "/staff-portal/staff-directory": [], [base]: event, [base + "/" + section]: view };
  api.get.mockImplementation(async path => {
    if (!(path in reads)) throw Error("Unexpected read " + path);
    return { data: reads[path] };
  });
  render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventDutiesResults section={section} />} />
  </Routes></MemoryRouter>);
}
beforeEach(() => jest.resetAllMocks());

test.each(["sections", "whole_event"])("FF-17-R009 a plan with work-fee terms and %s attendance names who accepts them", async rule => {
  open("duties", { event_id: event.id, attendance_rule: rule, version: 4, agreements: {}, sections: [], fee_terms: feeTerms });
  await screen.findByText(/Show chores agreement/);
  expect(screen.queryByText("The rider or their family accepts the work-fee terms on this page.", { exact: false })).not.toBeNull();
  expect(screen.queryByText("For a child, that is their guardian. For an adult rider, it is the rider or the account the barn bills for them, and a guardian who still pays for them. A rider whose guardian still agrees for them waits until they have taken over their own billing.", { exact: false })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Record attendance" })).toBeNull();
});

test("FF-17-R009 fee-backed withdrawal explains that staff cannot record the agreement again", async () => {
  open("duties", { event_id: event.id, attendance_rule: "sections", version: 4, agreements: { r1: accepted }, sections: [], fee_terms: feeTerms });
  await screen.findByRole("button", { name: "Withdraw agreement for Casey" });
  expect(screen.queryByText("Staff cannot record this agreement again after withdrawal.")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Record attendance" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["placing cannot be greater than class_size.", "The placing cannot be greater than the class size."],
  ["Unrecognized internal validation detail", "Check the values and try again."],
])("FF-17-R011 a result refusal %s explains the error, retains the numbers and sends one write", async (detail, message) => {
  api.put.mockRejectedValueOnce({ response: { status: 422, data: { detail } } });
  open("results", { event_id: event.id, results: [] });
  fireEvent.click(await screen.findByRole("button", { name: "Record result for Casey" }));
  fireEvent.change(screen.getByLabelText("Result source"), { target: { value: "trainer_observed" } });
  fireEvent.change(screen.getByLabelText("Source reference"), { target: { value: "Show sheet" } });
  fireEvent.change(screen.getByLabelText("Placing"), { target: { value: "10" } });
  fireEvent.change(screen.getByLabelText("Class size"), { target: { value: "9" } });
  fireEvent.click(screen.getByRole("button", { name: "Save result" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe(message));
  expect(screen.queryByLabelText("Placing")?.value).toBe("10");
  expect(screen.queryByLabelText("Class size")?.value).toBe("9");
  expect(screen.queryByText(detail)).toBeNull();
  expect(api.put.mock.calls.map(([url, body]) => [url, body.placing, body.class_size])).toEqual([[base + "/entries/entry/result", 10, 9]]);
});
