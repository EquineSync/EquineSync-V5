import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import TrainingEventDutiesResults from "./TrainingEventDutiesResults";

const mockUser = { id: "trainer", barn_id: "home-barn", role: "trainer", minor_status: "adult" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const base = "/training-events/spring-show";
const resultsPath = base + "/results";
const entry = { id: "entry-1", rider_id: "rider-1", rider_name: "Casey", state: "entered" };
const saved = { entry_id: entry.id, rider_id: entry.rider_id, rider_name: entry.rider_name, version: 2,
  result: { outcome: "completed", source: { kind: "show_office_results", reference: "Signed result" }, placing: 1 },
  review: { feedback: "Balanced round", next_steps: null }, published: null, published_is_current: false };
const event = { id: "spring-show", title: "Spring show", status: "closed", can_manage: true, entries: [entry] };
const success = "Published. The rider and authorized family can see the result and feedback.";
const uncertain = "Publication is unconfirmed. The rider and authorized family may already be able to see this version.";
const scope = { _expectedUser: mockUser.id, _expectedBarn: mockUser.barn_id };
const envelope = row => ({ event_id: event.id, results: [row] });

function publication(review) {
  return envelope({ ...saved, version: 3, published_is_current: true,
    published: { at: "2026-12-02T18:00:00Z", record_version: saved.version, public: { result: saved.result, review } } });
}

async function submitWithDirectResponse(directResponse) {
  let finishReread;
  const pendingReread = new Promise(resolve => { finishReread = data => resolve({ status: 200, data }); });
  let initialRead = true;
  api.get.mockImplementation(async path => {
    if (path === "/training-events/capabilities") return { data: { available: true, results: true } };
    if (path === base) return { data: event };
    if (path !== resultsPath) throw Error("Unexpected read " + path);
    if (!initialRead) return pendingReread;
    initialRead = false;
    return { data: envelope(saved) };
  });
  api.post.mockResolvedValueOnce({ status: 200, data: directResponse });
  render(<MemoryRouter initialEntries={[resultsPath]}><Routes>
    <Route path="/training-events/:eventId/results" element={<TrainingEventDutiesResults section="results" />} />
  </Routes></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Publish result and feedback to rider and authorized family…" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm publishing result and feedback to rider and authorized family" }));
  await act(async () => {});
  return finishReread;
}

function checkSingleWriteAndScopedReread() {
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(base + "/entries/entry-1/publish-result",
    { version: saved.version, request_id: expect.any(String) }, scope);
  expect(api.get.mock.calls.filter(([url]) => url === resultsPath)).toEqual([[resultsPath, scope], [resultsPath, scope]]);
}

beforeEach(() => { jest.resetAllMocks(); });

test("FF-17-R011 an incomplete receipt in a direct 200 confirms publication only after a scoped read returns the submitted snapshot", async () => {
  const finishReread = await submitWithDirectResponse(publication(null));
  expect(screen.queryByText(success)).toBeNull();
  expect(document.activeElement?.textContent).toBe(uncertain);
  checkSingleWriteAndScopedReread();
  await act(async () => { finishReread(publication(saved.review)); });
  expect(document.activeElement?.textContent).toBe(success);
  expect(screen.queryByText("Published")).not.toBeNull();
  expect(screen.queryByText(uncertain)).toBeNull();
  checkSingleWriteAndScopedReread();
});

test("FF-17-R011 a mismatched snapshot in a direct 200 stays unconfirmed when the scoped read also lacks a complete receipt", async () => {
  const finishReread = await submitWithDirectResponse(publication({ feedback: "Different saved feedback", next_steps: null }));
  expect(screen.queryByText(success)).toBeNull();
  expect(document.activeElement?.textContent).toBe(uncertain);
  checkSingleWriteAndScopedReread();
  await act(async () => { finishReread(publication({ feedback: "Balanced round" })); });
  expect(screen.queryByText(success)).toBeNull();
  expect(screen.queryByText("Published")).toBeNull();
  expect(screen.queryByText(uncertain)).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Check current status" })).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Retry this publication" })).toBeNull();
  checkSingleWriteAndScopedReread();
});
