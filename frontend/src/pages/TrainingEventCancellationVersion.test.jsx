import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventTravel from "./TrainingEventTravel";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "local" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const event = { id: "show", title: "Winter show", status: "open", can_manage: true, entries: [] };
const base = "/training-events/" + event.id;
const cancelPath = base + "/trips/first/cancel";
const checkPath = base + "/trips/second/checklist/water";
function view(version, done = false, cancelled = false) {
  const trip = { id: "first", label: "First trailer", version, kind: "trailer", direction: "to_event", cancelled,
    load: [], observations: [], checklist: [], status: { departed: false, arrived: false, horses_loaded: [] },
    notes: "Plan revision " + version };
  return { event_id: event.id, flags: [], stabling: [], trips: [trip, { ...trip, id: "second", label: "Second trailer",
    notes: null, version: version - 1, cancelled: false, checklist: [{ id: "water", label: "Water", done }] }] };
}

function openTransport(version) {
  let current = view(version);
  api.get.mockImplementation(async path => {
    if (path === "/training-events/capabilities") return { data: { available: true } };
    if (path === base) return { data: event };
    if (path === base + "/logistics") return { data: current };
    if (path === "/staff-portal/staff-directory") return { data: { items: [] } };
    throw Error("Unexpected read " + path);
  });
  api.post.mockImplementation(async (path, body) => {
    if (path === checkPath) {
      // The full logistics response includes the independent change to the first trailer's plan.
      current = view(current.trips[0].version + 1, body.done);
    } else if (path === cancelPath) {
      if (body.version !== current.trips[0].version) throw { response: { status: 409, data: { detail: { code: "trip_changed" } } } };
      current = view(body.version + 1, current.trips[1].checklist[0].done, true);
    } else throw Error("Unexpected write " + path);
    return { data: current };
  });
  render(<MemoryRouter initialEntries={[base + "/transport"]}><Routes>
    <Route path="/training-events/:eventId/transport" element={<TrainingEventTravel section="transport" />} />
  </Routes></MemoryRouter>);
}

async function press(name) {
  const button = await screen.findByRole("button", { name });
  await act(async () => { fireEvent.click(button); });
}
function enterReason(value) {
  fireEvent.change(screen.getByLabelText("Reason for cancellation"), { target: { value } });
}
const cancellations = () => api.post.mock.calls.filter(([path]) => path === cancelPath).map(([,body]) => body);

beforeEach(() => { jest.resetAllMocks(); });

test("FF-17-R004 confirming cancellation uses the plan version when opened and a changed plan requires fresh confirmation", async () => {
  openTransport(3);
  await press("Mark Water done");
  await screen.findByText("Plan revision 4");
  await press("Cancel First trailer");
  enterReason("Trailer unavailable");
  await press("Mark Water open");
  expect(screen.queryByText("Plan revision 5")).not.toBeNull();
  expect(screen.queryByLabelText("Reason for cancellation")?.value).toBe("Trailer unavailable");

  await press("Confirm cancellation");
  expect(cancellations()).toEqual([{ version: 4, reason: "Trailer unavailable", request_id: expect.any(String) }]);
  await screen.findByText(/This event changed\. Review the latest details/);
  expect(screen.queryByLabelText("Reason for cancellation")).toBeNull();
  expect(api.get.mock.calls.filter(([path]) => path === base + "/logistics")).toHaveLength(2);
  await press("Cancel First trailer");
  expect(screen.queryByLabelText("Reason for cancellation")?.value).toBe("");
  expect(cancellations()).toHaveLength(1);
  enterReason("Revised plan reviewed");
  await press("Confirm cancellation");
  await screen.findByText("Trip cancelled.");
  const [stale, fresh] = cancellations();
  expect(fresh).toEqual({ version: 5, reason: "Revised plan reviewed", request_id: expect.any(String) });
  expect(fresh.request_id).not.toBe(stale.request_id);
  expect(screen.queryByRole("button", { name: "Cancel First trailer" })).toBeNull();
});

test("FF-17-R004 an unchanged unconfirmed cancellation retry retains the opening version and request ID across a second trip save", async () => {
  openTransport(4);
  await press("Cancel First trailer");
  enterReason("Carrier unavailable");
  // No confirmation or committed cancellation is known to the browser; this fixture leaves the trip active.
  api.post.mockRejectedValueOnce(Error("Connection lost"));
  await press("Confirm cancellation");
  await screen.findByText("The change could not be confirmed. You can try again.");
  const [original] = cancellations();
  expect(original).toEqual({ version: 4, reason: "Carrier unavailable", request_id: expect.any(String) });
  await press("Mark Water done");
  await screen.findByText("Plan revision 5");
  await press("Confirm cancellation");
  expect(cancellations()).toEqual([original, original]);
});
