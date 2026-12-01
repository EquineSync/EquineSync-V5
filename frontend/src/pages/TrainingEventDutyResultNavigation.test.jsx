import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));

const first = "/training-events/first";
const second = "/training-events/second";
const entry = { id: "first-entry", state: "entered", rider_name: "Casey", rider_id: "r1" };
const event = { id: "first", title: "First event", status: "closed", can_manage: true, entries: [entry] };
const saved = { entry_id: entry.id, rider_name: "Casey", rider_id: "r1", version: 2,
  result: { outcome: "completed", source: { kind: "show_office_results", reference: "First event sheet" } },
  review: { feedback: "First event feedback", next_steps: null }, published: null, published_is_current: false };

function open(section, reads) {
  api.get.mockImplementation(async path => {
    if (path === "/training-events/capabilities") return { data: { available: true, results: true } };
    if (!(path in reads)) throw Error("Unexpected read " + path);
    return { data: reads[path] };
  });
  render(<MemoryRouter initialEntries={[first + "/" + section]}>
    <Link to={second + "/" + section}>Go to second event</Link>
    <Routes><Route path={"/training-events/:eventId/" + section} element={<TrainingEventDutiesResults section={section} />} /></Routes>
  </MemoryRouter>);
}
beforeEach(() => jest.resetAllMocks());

test("FF-17-R009 moving to a second event clears the rider, scope and checked section", async () => {
  const plan = { event_id: "first", version: 4, attendance_rule: "sections", agreements: {},
    sections: [{ key: "arrival", enabled: true, title: "Arrival", items: [] }] };
  open("duties", { "/staff-portal/staff-directory": [], [first]: event, [first + "/duties"]: plan,
    [second]: { ...event, id: "second", title: "Second event", entries: [{ ...entry, id: "second-entry" }] },
    [second + "/duties"]: { ...plan, event_id: "second", version: 8 } });
  fireEvent.change(await screen.findByLabelText("Rider attending"), { target: { value: "r1" } });
  fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Arrival" }));
  expect(screen.getByRole("button", { name: "Record attendance" }).disabled).toBe(false);
  fireEvent.click(screen.getByRole("link", { name: "Go to second event" }));
  await screen.findByText("Second event");
  await screen.findByLabelText("Rider attending");
  expect(screen.getByLabelText("Rider attending").value).toBe("");
  expect(screen.getByLabelText("Agreed attendance").value).toBe("whole_event");
  expect(screen.getByRole("button", { name: "Record attendance" }).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Agreed attendance"), { target: { value: "sections" } });
  expect(screen.queryByRole("checkbox", { name: "Arrival" })?.checked).toBe(false);
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-17-R011 losing the first event's publication response after navigation cannot expose its draft or offer a retry in the second event", async () => {
  let rejectPublication;
  api.post.mockImplementationOnce(() => new Promise((_, reject) => { rejectPublication = reject; }));
  open("results", { [first]: event, [first + "/results"]: { event_id: "first", results: [saved] },
    [second]: { ...event, id: "second", title: "Second event", entries: [] },
    [second + "/results"]: { event_id: "second", results: [] } });
  fireEvent.click(await screen.findByRole("button", { name: /^Publish result and feedback/ }));
  fireEvent.click(screen.getByRole("button", { name: /^Confirm publishing result and feedback/ }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("link", { name: "Go to second event" }));
  await screen.findByText("No actual results recorded.");
  await act(async () => { rejectPublication(Error("Lost response for first event")); });
  expect(screen.queryAllByText(/First event sheet|First event feedback|Publication is unconfirmed/)).toHaveLength(0);
  expect(screen.queryAllByRole("button", { name: /confirm publishing|retry this publication|check current status/i })).toHaveLength(0);
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([first + "/entries/first-entry/publish-result"]);
  expect(api.get.mock.calls.filter(([url]) => url === first + "/results")).toHaveLength(1);
});
