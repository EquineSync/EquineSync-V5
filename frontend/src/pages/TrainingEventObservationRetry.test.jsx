import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TrainingEventTravel from "./TrainingEventTravel";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "local" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const event = { id: "show", title: "Winter show", status: "open", can_manage: true, entries: [] };
const base = "/training-events/" + event.id;
const observations = base + "/trips/first/observations";
const observedAt = "2026-12-01T08:10";
const first = { id: "first", label: "First trailer", kind: "trailer", direction: "to_event", version: 4,
  observations: [], checklist: [], load: [], status: { departed: false, arrived: false, horses_loaded: [] } };
const item = { id: "water", label: "Pack water", done: false };
const second = { ...first, id: "second", label: "Second trailer", version: 2, checklist: [item] };
const initial = { event_id: event.id, trips: [first, second], flags: [], stabling: [] };
const committed = { ...first, version: 5, status: { ...first.status, departed: true },
  observations: [{ id: "departure", kind: "departed", at: observedAt, note: "Left the barn", horse_id: null }] };

function click(name) {
  fireEvent.click(screen.getByRole("button", { name }));
}

async function submitAndLoseConfirmation() {
  let projection = initial;
  api.get.mockImplementation(async path => {
    if (path === "/training-events/capabilities") return { data: { available: true } };
    if (path === base) return { data: event };
    if (path === base + "/logistics") return { data: projection };
    if (path === "/staff-portal/staff-directory") return { data: { items: [] } };
    throw Error("Unexpected read " + path);
  });
  // The following logistics read can see the committed observation even though its POST lost the response.
  api.post.mockImplementationOnce(async () => {
    projection = { ...initial, trips: [committed, second] };
    throw Error("Connection lost before confirmation");
  });
  render(<MemoryRouter initialEntries={[base + "/transport"]}><Routes>
    <Route path="/training-events/:eventId/transport" element={<TrainingEventTravel section="transport" />} />
  </Routes></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Record observation for First trailer" }));
  fireEvent.change(screen.getByLabelText("Observed at (barn time)"), { target: { value: observedAt } });
  fireEvent.change(screen.getByLabelText("Observation note"), { target: { value: "Left the barn" } });
  click("Save observation");
  await screen.findByText("The change could not be confirmed. You can try again.");
}

beforeEach(() => jest.resetAllMocks());

test("FF-17-R004 retrying an unconfirmed observation after another trip saves reuses the entire original request", async () => {
  await submitAndLoseConfirmation();
  const firstRequest = api.post.mock.calls[0].slice(0, 2);
  expect(firstRequest).toEqual([observations, { version: 4, kind: "departed", at: observedAt,
    note: "Left the barn", horse_id: null, request_id: expect.stringMatching(/^[a-zA-Z0-9_-]{6,128}$/) }]);

  const updated = { ...initial, trips: [committed, { ...second, version: 3, checklist: [{ ...item, done: true }] }] };
  api.post.mockResolvedValue({ data: updated });
  click("Mark Pack water done");
  await screen.findByText("Checklist updated.");
  expect(api.post.mock.calls[1].slice(0, 2)).toEqual([base + "/trips/second/checklist/water",
    expect.objectContaining({ version: 2, done: true })]);
  expect(screen.queryByText("Departure recorded")).not.toBeNull();
  expect(screen.queryByLabelText("Observation note")?.value).toBe("Left the barn");

  click("Save observation");
  await screen.findByText("Observation saved.");
  expect(api.post.mock.calls.slice(2).map(call => call.slice(0, 2))).toEqual([firstRequest]);
});

test("FF-17-R004 editing an unconfirmed observation uses a distinct request and a genuine stale conflict clears the draft", async () => {
  await submitAndLoseConfirmation();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "trip_changed" } } } });
  fireEvent.change(screen.getByLabelText("Observation note"), { target: { value: "New departure note" } });
  click("Save observation");
  await screen.findByText(/This event changed\. Review the latest details/);
  const reopen = await screen.findByRole("button", { name: "Record observation for First trailer" });
  const attempts = api.post.mock.calls.map(call => call[1]);
  expect(attempts.map(body => [body.version, body.note])).toEqual([[4, "Left the barn"], [4, "New departure note"]]);
  expect(attempts[1].request_id).toEqual(expect.any(String));
  expect(attempts[1].request_id).not.toBe(attempts[0].request_id);
  expect(screen.queryByLabelText("Observation note")).toBeNull();
  expect(screen.queryByText("Departure recorded")).not.toBeNull();
  expect(api.get.mock.calls.filter(([path]) => path === base + "/logistics")).toHaveLength(2);

  fireEvent.click(reopen);
  expect(screen.queryByLabelText("Observed at (barn time)")?.value).toBe("");
  expect(screen.queryByLabelText("Observation note")?.value).toBe("");
  fireEvent.change(screen.getByLabelText("Observation"), { target: { value: "arrived" } });
  fireEvent.change(screen.getByLabelText("Observed at (barn time)"), { target: { value: "2026-12-01T10:00" } });
  const arrival = { id: "arrival", kind: "arrived", at: "2026-12-01T10:00", horse_id: null, note: null };
  api.post.mockResolvedValueOnce({ data: { ...initial, trips: [{ ...committed, version: 6,
    observations: [...committed.observations, arrival], status: { ...committed.status, arrived: true } }, second] } });
  click("Save observation");
  await screen.findByText("Observation saved.");
  const latest = api.post.mock.calls[2][1];
  expect(latest).toEqual({ version: 5, kind: "arrived", at: arrival.at, horse_id: null, note: null, request_id: expect.any(String) });
  expect(attempts.map(body => body.request_id)).not.toContain(latest.request_id);
});
