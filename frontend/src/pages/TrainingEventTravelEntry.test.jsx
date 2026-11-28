import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { TrainingEventDetail } from "./TrainingEvents";
import { api } from "../lib/api";
import { resetTrainingEventsAvailable } from "../lib/trainingEventsCapability";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
const base = "/training-events/e1";
const entries = [
  ["Transport and stabling", "/transport"],
  ["Event cost estimates", "/costs"],
  ["Event itinerary", "/itinerary"],
];
function open(available = true, minor = false, minorStatus = "minor_13_to_17") {
  mockUser = { id: "family", barn_id: "barn", role: minor ? "rider" : "parent", minor_status: minor ? minorStatus : "adult" };
  api.get.mockImplementation(async url => {
    if (url === "/training-events/capabilities") return { data: { available } };
    if (url === base) return { data: { id: "e1", title: "Harvest Show", status: "closed", divisions: [], can_manage: false, my_entries: [] } };
    if (url === base + "/documents") return { data: { requirements: [], entries: [], can_review: false } };
    throw Error("Unexpected read " + url);
  });
  return render(<MemoryRouter initialEntries={[base]}><Routes>
    <Route path="/training-events/:eventId" element={<TrainingEventDetail />} />
  </Routes></MemoryRouter>);
}
beforeEach(() => { jest.clearAllMocks(); resetTrainingEventsAvailable(); });

test("FF-17-R004/R006/R007 an authorized family can reach the three event pages from the event", async () => {
  open();
  await screen.findByRole("heading", { name: "Harvest Show" });
  for (const [name, suffix] of entries) expect(screen.queryByRole("link", { name })?.getAttribute("href")).toBe(base + suffix);
});

test.each(["minor_13_to_17", null])("FF-17-R006 the %s age rider has no cost link on the event", async status => {
  open(true, true, status);
  await screen.findByRole("heading", { name: "Harvest Show" });
  expect(screen.queryByRole("link", { name: "Event itinerary" })?.getAttribute("href")).toBe(base + "/itinerary");
  expect(screen.queryByRole("link", { name: "Event cost estimates" })).toBeNull();
});

test("FF-17-R004/R006/R007 an events switch-off answer offers none of the three entries", async () => {
  open(false);
  await screen.findByText(/not switched on/i);
  for (const [name] of entries) expect(screen.queryByRole("link", { name })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/training-events/capabilities"]);
});
