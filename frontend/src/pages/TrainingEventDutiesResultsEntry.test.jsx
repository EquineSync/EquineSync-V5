import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { TrainingEventDetail } from "./TrainingEvents";
import { api } from "../lib/api";
import { resetTrainingEventsAvailable, trainingEventsAvailable, useTrainingEventCapabilities } from "../lib/trainingEventsCapability";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
const base = "/training-events/fixture-event";
beforeEach(() => { jest.clearAllMocks(); resetTrainingEventsAvailable(); mockActor = { id: "coach", barn_id: "local", role: "trainer" }; });

test.each([[true, true], [true, false], [false, false], [false, true]])(
  "FF-17-R009/R011 event links follow events %s and results %s independently", async (events, results) => {
    api.get.mockImplementation(async path => {
      if (path === "/training-events/capabilities") return { data: { available: events, results } };
      if (path === base) return { data: { id: "fixture-event", title: "Spring clinic", status: "draft", divisions: [], entries: [], can_manage: true } };
      if (path === base + "/documents") return { data: { requirements: [], entries: [] } };
      throw Error("Unexpected read " + path);
    });
    render(<MemoryRouter initialEntries={[base]}><Routes>
      <Route path="/training-events/:eventId" element={<TrainingEventDetail />} />
    </Routes></MemoryRouter>);
    if (events) await screen.findByRole("heading", { name: "Spring clinic" });
    else await screen.findByText(/not switched on/i);
    await act(async () => {});
    expect(screen.queryByRole("link", { name: "Duties and attendance" })?.getAttribute("href")).toBe(events ? base + "/duties" : undefined);
    expect(screen.queryByRole("link", { name: "Results and review" })?.getAttribute("href")).toBe(events && results ? base + "/results" : undefined);
  });

test.each([["parent", true], ["veterinarian", false]])("FF-17 a %s with event access %s is offered only authorized duties and results entries", async (role, permitted) => {
  mockActor = { id: "reader", role, barn_id: "local" };
  api.get.mockImplementation(async path => {
    if (path === "/training-events/capabilities") return { data: { available: true, results: true } };
    if (path === base && !permitted) throw { response: { status: 403 } };
    if (path === base) return { data: { id: "fixture-event", title: "Spring clinic", can_manage: false, status: "closed", my_entries: [], divisions: [] } };
    if (path === base + "/documents") return { data: { requirements: [], entries: [] } };
    throw Error("Unexpected read");
  });
  render(<MemoryRouter initialEntries={[base]}><Routes><Route path="/training-events/:eventId" element={<TrainingEventDetail />} /></Routes></MemoryRouter>);
  if (permitted) await screen.findByRole("heading", { name: "Spring clinic" });
  else await screen.findByRole("button", { name: "Try Again" });
  expect(screen.queryByRole("link", { name: "Duties and attendance" })?.getAttribute("href")).toBe(permitted ? base + "/duties" : undefined);
  expect(screen.queryByRole("link", { name: "Results and review" })?.getAttribute("href")).toBe(permitted ? base + "/results" : undefined);
});

test.each([["true", true, false, false], [1, true, false, false], [true, "true", true, false], [true, 1, true, false]])(
  "FF-17 event capability accepts literal booleans only (%p, %p)", async (available, results, hasEvents, hasResults) => {
    function Links() {
      const answer = useTrainingEventCapabilities();
      return answer && <p>{JSON.stringify(answer)}</p>;
    }
    api.get.mockResolvedValueOnce({ data: { available, results } });
    render(<Links />);
    await act(async () => {});
    expect(screen.queryByText(JSON.stringify({ available: hasEvents, results: hasResults, actsFor: [] }))).not.toBeNull();
  });

test.each([undefined, {}, { data: null }])("FF-17 a missing capability response body (%j) is retried on the next read", async first => {
  api.get.mockResolvedValueOnce(first).mockResolvedValueOnce({ data: { available: true, results: true } });
  expect(await trainingEventsAvailable()).toBe(false);
  expect(await trainingEventsAvailable()).toBe(true);
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/training-events/capabilities", "/training-events/capabilities"]);
});
