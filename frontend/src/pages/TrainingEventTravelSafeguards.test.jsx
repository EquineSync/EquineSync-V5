import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventTravel from "./TrainingEventTravel";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
const base = "/training-events/show";
const entry = { id: "entry", rider_id: "rider", rider_name: "Casey", horse_id: "horse", horse_name: "Raven", state: "entered" };
const transport = { event_id: "show", flags: [], stabling: [], trips: [{
  id: "trip", version: 4, kind: "trailer", direction: "to_event", label: "Return trailer",
  load: [{ horse_id: "horse", order: 1 }], checklist: [],
  observations: [{ id: "observed", kind: "loaded", horse_id: "horse", at: "2026-12-01T08:05" }],
  status: { departed: false, arrived: false, horses_loaded: ["horse"] },
}] };
const costs = { event_id: "show", version: 3, label: "Estimate only", parties: { rider: { lines: [], total_cents: 0 } },
  items: [{ id: "line", label: "Hauling", kind: "hauling", basis: "shared", amount_cents: 100 }],
  my_budgets: { rider: { max_cents: 20000, share_with_trainer: true } } };
const itinerary = { group: { event: { id: "show" }, divisions: [], duty_sections: [], trips: [] },
  personal: { entries: [], trips: [], stabling: [], duties: [], documents: [] }, itinerary_version: "v1",
  acknowledged_version: "v1", location_sharing: { can_consent: true, consented: false, note: "No location is collected." } };

function open(section, staff, estimate = costs) {
  mockUser = { id: staff ? "trainer" : "guardian", barn_id: "barn", role: staff ? "trainer" : "parent", minor_status: "adult" };
  const event = { id: "show", title: "Local show", status: "closed", can_manage: staff, [staff ? "entries" : "my_entries"]: [entry] };
  const replies = { "/training-events/capabilities": { available: true }, [base]: event,
    [base + "/logistics"]: transport, [base + "/estimate"]: estimate, [base + "/itinerary"]: itinerary, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async path => ({ data: replies[path] }));
  api.post.mockResolvedValue({ data: transport });
  api.put.mockResolvedValue({ data: costs });
  render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventTravel section={section} />} />
  </Routes></MemoryRouter>);
}

beforeEach(() => jest.clearAllMocks());

test.each([
  [["rider"], "Shared with Casey’s trainer."],
  // The share stays the family's choice, but with no trainer now no one is shown it.
  [undefined, "Marked as shared, but Casey has no trainer at this barn now, so no trainer sees it."],
])("FF-36-R006 an existing share names only the rider's own trainer as its audience (trainer: %p)", async (linked, line) => {
  open("costs", false, { ...costs, trainer_linked: linked });
  await screen.findByRole("heading", { name: "Casey" });
  expect(screen.queryByText(line)).not.toBeNull();
  expect(screen.queryByText("A shared limit is seen only by Casey’s own trainer or trainers at this barn, not by barn managers, administrators or people given training-management access. Sharing doesn’t authorise spending or set a cap.")).not.toBeNull();
  expect(screen.queryByText("If you share it, trainers and managers at this barn, barn administrators, and people given training-management access here can see it.")).toBeNull();
});

test("FF-17-R007 server can_consent true still offers no location consent action", async () => {
  open("itinerary", false);
  const title = await screen.findByRole("heading", { name: "Location consent" });
  const consent = within(title.parentElement);
  expect(consent.queryByText("Location consent · Not given")).not.toBeNull();
  expect(consent.queryAllByRole("button")).toHaveLength(0);
  expect(consent.queryAllByRole("checkbox")).toHaveLength(0);
  expect(consent.queryAllByRole("switch")).toHaveLength(0);
});

test("FF-17-R004 a whitespace-only trip cancellation reason shows a focused validation message without sending a write", async () => {
  open("transport", true);
  fireEvent.click(await screen.findByRole("button", { name: "Cancel Return trailer" }));
  const reason = screen.getByLabelText("Reason for cancellation");
  fireEvent.change(reason, { target: { value: "   " } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm cancellation" }));
  await act(async () => {});
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByLabelText("Reason for cancellation")?.value).toBe("   ");
  expect(reason.required).toBe(true);
  const alert = screen.queryByRole("alert");
  expect(alert?.textContent).toBe("Enter a reason.");
  expect([reason, alert]).toContain(document.activeElement);
  fireEvent.change(reason, { target: { value: "New reason" } });
  expect(screen.queryByText("Enter a reason.")).toBeNull();
  expect(screen.queryByText("Trip cancelled.")).toBeNull();
});

test("FF-17-R004 a whitespace-only observation correction reason shows a focused validation message without sending a write", async () => {
  open("transport", true);
  fireEvent.click(await screen.findByRole("button", { name: "Correct loaded at 2026-12-01 08:05" }));
  const reason = screen.getByLabelText("Reason for correction");
  fireEvent.change(reason, { target: { value: "   " } });
  fireEvent.click(screen.getByRole("button", { name: "Save observation" }));
  await act(async () => {});
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByLabelText("Reason for correction")?.value).toBe("   ");
  expect(reason.required).toBe(true);
  const alert = screen.queryByRole("alert");
  expect(alert?.textContent).toBe("Enter a reason.");
  expect([reason, alert]).toContain(document.activeElement);
  fireEvent.change(reason, { target: { value: "New reason" } });
  expect(screen.queryByText("Enter a reason.")).toBeNull();
  expect(screen.queryByText("Observation saved.")).toBeNull();
});

test("FF-17-R006 a single decimal digit in a dollar estimate sends 1.5 dollars as exactly 150 cents", async () => {
  open("costs", true);
  fireEvent.click(await screen.findByRole("button", { name: "Edit estimate" }));
  fireEvent.change(screen.getByLabelText("Amount in dollars"), { target: { value: "1.5" } });
  fireEvent.click(screen.getByRole("button", { name: "Save estimate" }));
  await act(async () => {});
  expect(api.put.mock.calls[0]?.[0]).toBe(base + "/estimate");
  expect(api.put.mock.calls[0]?.[1].items[0].amount_cents).toBe(150);
});

test("FF-17-R006 a grouped dollar estimate submits exact cents through the edit form", async () => {
  open("costs", true);
  fireEvent.click(await screen.findByRole("button", { name: "Edit estimate" }));
  const amount = screen.getByLabelText("Amount in dollars");
  fireEvent.change(amount, { target: { value: "1,23.4" } });
  fireEvent.click(screen.getByRole("button", { name: "Save estimate" }));
  expect(api.put).not.toHaveBeenCalled();
  fireEvent.change(amount, { target: { value: "$1,234.56" } });
  fireEvent.click(screen.getByRole("button", { name: "Save estimate" }));
  await act(async () => {});
  expect(api.put.mock.calls.map(([path, body]) => [path, body.items[0].amount_cents])).toEqual([[base + "/estimate", 123456]]);
});
