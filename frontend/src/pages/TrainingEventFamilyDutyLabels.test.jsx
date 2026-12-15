import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "guardian", role: "parent", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const base = "/training-events/junior";
const first = "opaque-rider-z";
const second = "opaque-rider-a";
const firstLabel = "Casey (rider 1 of 2)";
const secondLabel = "Casey (rider 2 of 2)";
const entry = (id, rider_id, rider_name, division_id) => ({ id, rider_id, rider_name, division_id, state: "entered" });
const myEntries = [
  entry("opaque-entry-1", first, "Casey", "flat"),
  entry("opaque-entry-2", first, "Casey", "fences"),
  entry("opaque-entry-3", second, "Casey", "fences"),
];
const duty = (id, rider_id) => ({ id, rider_id, label: "Carry water", section: "Arrival", status: "open" });
const firstDuty = duty("opaque-item-z", first);
const secondDuty = duty("opaque-item-a", second);
const whole = { scope: "whole_event", sections: [] };
const arrival = { scope: "sections", sections: ["arrival"] };

function open(entries, agreements, duties, extraEvent = {}) {
  const event = { id: "junior", title: "Junior show", status: "open", can_manage: false, my_entries: entries, ...extraEvent };
  const projection = { event_id: event.id, version: 7, attendance_rule: "sections",
    sections: [{ key: "arrival", title: "Arrival" }], my_agreements: agreements, my_duties: duties };
  const reads = { "/training-events/capabilities": { available: true }, [base]: event, [base + "/duties"]: projection };
  api.get.mockImplementation(async path => {
    if (!(path in reads)) throw Error("Unexpected read " + path);
    return { data: reads[path] };
  });
  render(<MemoryRouter initialEntries={[base + "/duties"]}><Routes>
    <Route path="/training-events/:eventId/duties" element={<TrainingEventDutiesResults section="duties" />} />
  </Routes></MemoryRouter>);
  return projection;
}

beforeEach(() => jest.resetAllMocks());

test.each([true, false])("FF-17-R009 family agreements keep each Casey's roster identity when both have an agreement (%s)", async both => {
  const entries = both ? myEntries : myEntries.map(row => row.rider_id === first ? { ...row, state: "interested" } : row);
  open(entries, both ? { [second]: arrival, [first]: whole } : { [second]: arrival }, []);
  await screen.findByText("No duties are assigned to you or your riders.");
  expect(screen.queryByText(secondLabel + " · sections · Arrival")).not.toBeNull();
  expect(screen.queryAllByText(firstLabel + " · whole event")).toHaveLength(both ? 1 : 0);
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R009 the only assigned family duty uses the second rider's full-roster label", async () => {
  open(myEntries, { [second]: arrival }, [secondDuty]);
  const row = (await screen.findByText("Carry water")).closest("li");
  expect(row.textContent).toContain(secondLabel);
  expect(row.textContent).not.toMatch(/opaque-|rider 1 of 2/i);
  expect(screen.queryByText(secondLabel + " · sections · Arrival")).not.toBeNull();
});

test("FF-17-R009 a guardian can choose either namesake's identical duty and submit only the selected item", async () => {
  // Duty order differs from event order. A record belongs to an item, not the position of a rider in either list.
  const view = open(myEntries, { [first]: whole, [second]: arrival }, [secondDuty, firstDuty]);
  api.post.mockResolvedValueOnce({ data: { ...view, version: 8, my_duties: [{ ...secondDuty, status: "done" }, firstDuty] } });
  await screen.findByRole("heading", { name: "Your duties" });
  const actionsFor = label => screen.queryAllByRole("button", { name: name => name.includes("Carry water") && name.includes(label) });
  const chosen = actionsFor(secondLabel);
  expect(chosen).toHaveLength(1);
  expect(actionsFor(firstLabel)).toHaveLength(1);
  expect(screen.queryAllByRole("button", { name: /opaque-/ })).toHaveLength(0);
  const row = chosen[0].closest("li");
  expect(row.textContent).toContain(secondLabel);
  expect(document.body.textContent).not.toMatch(/opaque-/);
  fireEvent.click(chosen[0]);
  fireEvent.click(within(row).getByRole("button", { name: "Save outcome" }));
  await waitFor(() => expect(document.activeElement?.textContent).toBe("Outcome saved."));
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [base + "/duties/items/opaque-item-a/outcome", { version: 7, status: "done", evidence: null, request_id: expect.any(String) }],
  ]);
  expect(row.textContent).toMatch(/Status · done/i);
  expect(within(row).queryByRole("button")).toBeNull();
  expect(screen.queryAllByRole("button", { name: /Record outcome/ })).toHaveLength(1);
});

test("FF-17-R009 a unique family rider keeps the authorized name despite a conflicting staff or released roster", async () => {
  const own = entry("opaque-entry-own", second, "Morgan Lee", "flat");
  // Extra staff fields deliberately challenge the rendering boundary. A released roster carries display names only.
  open([own], { [second]: whole }, [secondDuty], {
    entries: [entry("opaque-entry-staff", second, "Staff-only alias", "flat")],
    rider_names: { [second]: "Staff-only alias" },
    roster: [{ rider_name: "Morgan Lee" }, { rider_name: "Other household" }],
  });
  const row = (await screen.findByText("Carry water")).closest("li");
  expect(screen.queryByText("Morgan Lee · whole event")).not.toBeNull();
  expect(row.textContent).toContain("Morgan Lee");
  expect(document.body.textContent).not.toMatch(/Staff-only alias|Other household|rider 1 of|opaque-/i);
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/training-events/capabilities", base, base + "/duties"]);
});

test("FF-17-R009 a whitespace family name never borrows a matching staff identity for an authorized duty", async () => {
  const own = entry("opaque-entry-own", first, "   ", "flat");
  open([own], { [first]: whole }, [firstDuty], {
    entries: [entry("opaque-entry-staff", first, "Staff-only alias", "flat")],
    rider_names: { [first]: "Private staff name" },
    roster: [{ rider_name: "Other household" }],
  });
  const row = (await screen.findByText("Carry water")).closest("li");
  expect(within(row).queryAllByRole("button", { name: /Record outcome/ })).toHaveLength(1);
  expect(document.body.textContent).not.toMatch(/Staff-only alias|Private staff name|Other household|opaque-/);
  expect(screen.queryAllByRole("button", { name: /Staff-only alias|Private staff name|Other household|opaque-/ })).toHaveLength(0);
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R009 an unrelated family receives no attendance or outcome action from other roster fields", async () => {
  open([], {}, [], { entries: myEntries, rider_names: { [first]: "Staff-only alias" }, roster: [{ rider_name: "Other household" }] });
  await screen.findByText("No duties are assigned to you or your riders.");
  expect(screen.queryAllByRole("listitem")).toHaveLength(0);
  expect(screen.queryAllByRole("button")).toHaveLength(0);
  expect(document.body.textContent).not.toMatch(/Casey|Staff-only alias|Other household|opaque-/);
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/training-events/capabilities", base, base + "/duties"]);
  expect(api.post).not.toHaveBeenCalled();
});
