import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "guardian", role: "parent", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

test("FF-17-R009 a family can distinguish two identical duties for one rider and save the selected item", async () => {
  const base = "/training-events/spring-show";
  const rider = "opaque-rider";
  const entry = { id: "opaque-entry", rider_id: rider, rider_name: "Casey", state: "entered", division_id: "flat" };
  const event = {
    id: "spring-show", title: "Spring show", status: "open", can_manage: false, my_entries: [entry],
    roster_visibility: "names_released", roster: [{ division_id: "flat", rider_name: "Other household", horse_name: null }],
  };
  const first = { id: "opaque-item-z", rider_id: rider, section: "Arrival", label: "Carry water", status: "open" };
  const second = { ...first, id: "opaque-item-a" };
  const duties = {
    event_id: event.id, version: 7, attendance_rule: "whole_event", fee_terms: { version: 1, reference: "Avery Staff's fee terms" },
    sections: [{ key: "arrival", title: "Arrival" }], my_duties: [first, second],
    my_agreements: { [rider]: { scope: "whole_event", sections: [], fee_terms_version: 1,
      agreed_by_role: "family", agreed_by_user_id: "opaque-family-actor" } },
  };
  const reads = { "/training-events/capabilities": { available: true }, [base]: event, [base + "/duties"]: duties };
  api.get.mockImplementation(async path => ({ data: reads[path] }));
  const outcomePath = item => base + "/duties/items/" + item.id + "/outcome";
  api.post.mockImplementation(async (path, body) => ({ data: {
    ...duties, version: duties.version + 1,
    my_duties: duties.my_duties.map(item => path === outcomePath(item) ? { ...item, status: body.status } : item),
  } }));

  render(<MemoryRouter initialEntries={[base + "/duties"]}><Routes>
    <Route path="/training-events/:eventId/duties" element={<TrainingEventDutiesResults section="duties" />} />
  </Routes></MemoryRouter>);
  await screen.findByRole("heading", { name: "Your duties" });
  const actions = screen.queryAllByRole("button", { name: /^Record outcome for Carry water/ });
  expect(actions).toHaveLength(2);
  const labels = actions.map(action => action.textContent.trim().replace(/\s+/g, " "));
  expect(new Set(labels.map(label => label.toLowerCase())).size).toBe(2);
  for (const [index, action] of actions.entries()) {
    expect(action).toBeVisible();
    expect(action).toHaveAccessibleName(labels[index]);
  }
  const privateLabels = /opaque-|Avery Staff|Other household/i;
  expect(document.body.textContent).not.toMatch(privateLabels);
  expect(screen.queryAllByRole("button", { name: privateLabels })).toHaveLength(0);

  // The family projection lists both items in section order. Choose the second using its displayed name.
  const selected = screen.getByRole("button", { name: labels[1], exact: true });
  const row = within(selected.closest("li"));
  fireEvent.click(selected);
  fireEvent.change(row.getByLabelText("Outcome", { exact: true }), { target: { value: "not_done" } });
  fireEvent.change(row.getByLabelText("Outcome note"), { target: { value: "The trough was already full." } });
  fireEvent.click(row.getByRole("button", { name: "Save outcome" }));
  await screen.findByText("Outcome saved.");

  expect(api.post.mock.calls.map(([path, body]) => [path, body])).toEqual([
    [outcomePath(second), { version: 7, status: "not_done", evidence: "The trough was already full.", request_id: expect.any(String) }],
  ]);
  const openRow = within(screen.getByText("Status · open").closest("li"));
  expect(openRow.getByRole("button", { name: labels[0], exact: true })).toBeVisible();
  const recordedRow = within(screen.getByText("Status · not done").closest("li"));
  expect(recordedRow.queryByRole("button")).toBeNull();
});
