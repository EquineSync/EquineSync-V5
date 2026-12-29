// FF-14-R007-b: a late cancel while the lesson's package needed review used no credit, and the trainer's line says so.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

const lateCancel = { id: "l3", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet",
  start_time: "2026-10-01T10:00:00", status: "cancelled", cancelled: true, cancel_late: true, attendance: "late_cancel",
  completion_state: { delivery: "not_recorded", allocation: "not_used" } };
// No allocation state: a "held" state reads elsewhere as a use still to be resolved (core/package_late_cancel).
const held = { ...lateCancel, package_allocation_state: null, package_allocation_reason: "late_cancel_review" };
const SENTENCE = "No package credit was used for this late cancel: the package needed review when the lesson was cancelled.";

function mockLoads(lessons) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"reviewed"}});
    if (url === "/lessons") return Promise.resolve({ data: lessons });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley", minor_status: "adult" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    return Promise.resolve({ data: [] });
  });
}

test("FF-14-R007-b a late cancel while the package needed review says no credit was used", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([held]);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("lesson-late-cancel-no-credit-l3")).toHaveTextContent(SENTENCE);
});

test.each([
  ["a late cancel that used a credit", { ...lateCancel, package_allocation_state: "late_cancel",
    completion_state: { delivery: "not_recorded", allocation: "used_by_late_cancel" } }],
  ["a lesson held for another reason", { ...held, package_allocation_reason: "completion_review" }],
  ["a lesson whose package use is still held", { ...held, package_allocation_state: "held" }],
  ["a late cancel with nothing recorded", lateCancel],
])("FF-14-R007-b %s says nothing about review", async (_name, lesson) => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([lesson]);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByText("cancelled");
  expect(screen.queryByTestId("lesson-late-cancel-no-credit-l3")).toBeNull();
  expect(screen.queryByText(SENTENCE)).toBeNull();
});
