import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
const base = "/training-events/fixture-event";
const entry = { id: "en1", state: "entered", rider_id: "r1", rider_name: "Casey", horse_id: "h1", horse_name: "Raven", division_id: "d1" };
const event = { id: "fixture-event", title: "Spring clinic", status: "closed", discipline: "Jumping",
  entries: [entry], can_manage: true, divisions: [{ id: "d1", name: "Jumping" }] };
const duties = { event_id: event.id, version: 5, attendance_rule: "whole_event", fee_terms: null, agreements: {},
  sections: [{ key: "home_return", title: "Home return", enabled: true, items: [
    { id: "it1", label: "Put away tack", status: "open", assignee: null, evidence: null }] }] };
const result = { entry_id: "en1", rider_name: "Casey", horse_name: "Raven", division: "Jumping", version: 2,
  result: { outcome: "completed", source: { kind: "show_office_results", reference: "Signed sheet" }, faults: 0, placing: 1 },
  review: { feedback: "Steady round", next_steps: "Practice corners" }, published: null, published_is_current: false };
const results = { event_id: event.id, results: [result], note: "Actual results from a named source. Publishing makes them readable here; no notice is sent." };
let answers;
function open(section, staff = true) {
  mockUser = { id: "person", role: staff ? "trainer" : "rider", barn_id: "b1", minor_status: staff ? "adult" : "minor_13_to_17" };
  if (!staff) answers[base] = { ...event, can_manage: false, entries: undefined, my_entries: [entry] };
  return render(<MemoryRouter initialEntries={[base + "/" + section]}><Routes>
    <Route path={"/training-events/:eventId/" + section} element={<TrainingEventDutiesResults section={section} />} />
  </Routes></MemoryRouter>);
}
beforeEach(() => {
  jest.clearAllMocks();
  answers = { "/training-events/capabilities": { available: true, results: true }, [base]: event,
    [base + "/duties"]: duties, [base + "/results"]: results, "/staff-portal/staff-directory": [] };
  api.get.mockImplementation(async url => {
    if (!(url in answers)) throw Error("Unexpected read " + url);
    return { data: typeof answers[url] === "function" ? await answers[url]() : answers[url] };
  });
});

test("FF-17-R011 a human-sourced actual result shows its review and requires deliberate publication", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  open("results");
  await screen.findByText("Signed sheet");
  expect(screen.queryByText(/Steady round/)).not.toBeNull();
  expect(screen.queryByText(/Practice corners/)).not.toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  const button = screen.getByRole("button", { name: "Publish result" });
  fireEvent.click(button); fireEvent.click(button);
  expect(button).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe(base + "/entries/en1/publish-result");
  expect(body.version).toBe(2);
  expect(body.request_id).toEqual(expect.any(String));
  const saved = { ...results, results: [{ ...result, version: 3, published: { at: "2026-12-02T18:00:00Z", record_version: 2 }, published_is_current: true }] };
  answers[base + "/results"] = saved;
  await act(async () => finish({ data: saved }));
  await waitFor(() => expect(screen.queryByText("Result published.")).toHaveFocus());
});

test("FF-17-R011 the family's published copy has no staff editing, source inference or publish control", async () => {
  answers[base + "/results"] = { ...results, results: [{ entry_id: "en1", rider_name: "Casey", horse_name: "Raven", division: "Jumping",
    result: result.result, review: { feedback: "Shown to family", next_steps: "Corners" }, published_at: "2026-12-02T18:00:00Z",
    internal_note: "Unpublished follow-up" }] };
  open("results", false);
  await screen.findByText("Shown to family");
  expect(screen.queryByRole("button", { name: /publish|save result|save review/i })).toBeNull();
  expect(screen.queryByText(/Unpublished follow-up/)).toBeNull();
});

test("FF-17-R009 the minor's duties show their checklist without staff fee terms and family acceptance", async () => {
  answers[base + "/duties"] = { event_id: event.id, version: 3, attendance_rule: "sections",
    sections: [{ key: "home_return", title: "Home return" }], my_agreements: {}, my_duties: [
      { id: "it1", rider_id: "r1", section: "Home return", label: "Put away tack", status: "open" }],
    fee_terms: { reference: "Private agreed work fee", version: 4 } };
  open("duties", false);
  await screen.findByText("Put away tack");
  expect(screen.queryByText(/Private agreed work fee/)).toBeNull();
  expect(screen.queryByRole("button", { name: /accept fee|agree to attendance|save plan/i })).toBeNull();
});
