import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { TrainingEventDetail } from "./TrainingEvents";
import { api } from "../lib/api";
import { resetTrainingEventsAvailable } from "../lib/trainingEventsCapability";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "coach", barn_id: "local", role: "trainer" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
const base = "/training-events/fixture-event";
beforeEach(() => { jest.clearAllMocks(); resetTrainingEventsAvailable(); });

test.each([[true, true], [true, false], [false, false]])(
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
