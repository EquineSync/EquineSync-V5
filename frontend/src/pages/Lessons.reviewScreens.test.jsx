// The FF-15-R005 and R006 screens appear only while the API offers them (GET /lesson-review-screens,
// TRAINING_FEATURES=lesson_review_screens; lead, 16 Nov 2026).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../hooks/useProtectedDraft",()=>({__esModule:true,default:()=>({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:f=>f()})}));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const started = { id: "l1", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet", start_time: "2026-10-01T10:00:00Z", status: "scheduled" };

function mockLoads(offered) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "reviewed" } });
    if (url === "/lessons") return Promise.resolve({ data: [started] });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley", minor_status: "adult" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    if (url === "/lesson-review-screens") {
      if (offered === "other") return Promise.resolve({ data: [] });  // an answer that is not an offer
      return offered ? Promise.resolve({ data: { enabled: true } }) : Promise.reject({ response: { status: 404 } });
    }
    return Promise.resolve({ data: [] });
  });
}

test.each([["trainer"], ["barn_manager"]])("while the API offers them, the horse impact panel and a started lesson's record appear (%s)", async (role) => {
  useAuth.mockReturnValue({ user: { role } });
  mockLoads(true);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("lesson-impact-review")).toBeInTheDocument();
  expect(await screen.findByTestId("lesson-actuals-l1")).toBeInTheDocument();
});

test.each([[false], ["other"]])("while it doesn't (%s), neither appears", async (offered) => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads(offered);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("lesson-l1")).toBeInTheDocument();
  expect(screen.queryByTestId("lesson-impact-review")).toBeNull();
  expect(screen.queryByTestId("lesson-actuals-l1")).toBeNull();
});
