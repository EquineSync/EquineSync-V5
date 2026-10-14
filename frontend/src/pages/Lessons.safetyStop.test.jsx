// G1 A16 (V5F-073): a trainer raises a safety stop from a lesson; a manager lifts it.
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

const lesson = { id: "l1", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet", start_time: "2026-10-01T10:00:00", status: "scheduled" };
const stop = { id: "s1", subject_type: "horse", subject_id: "h1", subject_name: "Comet", reason: "Bolted twice", raised_at: "2026-10-01", raised_by_name: "Tess" };

function mockLoads({ stops = [] } = {}) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"reviewed"}});
    if (url === "/lessons") return Promise.resolve({ data: [lesson] });
    if (url === "/safety-stops") return Promise.resolve({ data: stops });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley", minor_status: "adult" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    return Promise.resolve({ data: [] });
  });
}

test("a trainer raises a stop on the lesson's horse with a reason", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads();
  api.post.mockResolvedValue({ data: stop });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-more-l1"));
  await userEvent.click(await screen.findByTestId("lesson-safety-stop-l1"));
  expect(screen.getByTestId("lesson-safety-stop-sheet")).toBeInTheDocument();
  expect(screen.getByTestId("lesson-safety-stop-submit")).toBeDisabled();
  await userEvent.selectOptions(screen.getByTestId("lesson-safety-stop-subject"), "horse");
  await userEvent.type(screen.getByTestId("lesson-safety-stop-reason"), "Bolted twice");
  await userEvent.click(screen.getByTestId("lesson-safety-stop-submit"));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/editor-commands/lesson_action/safety-stop",expect.objectContaining({data:{target_id:"l1",payload:{subject:"horse",reason:"Bolted twice"}}}),expect.any(Object)));
});

test("a trainer sees the active stop and its badge but cannot lift it; a manager can", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads({ stops: [stop] });
  const { unmount } = render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("safety-stop-s1")).toHaveTextContent("Bolted twice");
  expect(screen.getByTestId("lesson-safety-stop-badge-l1")).toBeInTheDocument();
  expect(screen.queryByTestId("safety-stop-lift-s1")).not.toBeInTheDocument();
  unmount();

  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.post.mockResolvedValue({ data: { ...stop, status: "lifted" } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("safety-stop-lift-s1"));
  expect(screen.getByTestId("safety-stop-lift-confirm-s1")).toBeDisabled();
  await userEvent.type(screen.getByTestId("safety-stop-lift-reason-s1"), "Vet cleared");
  await userEvent.click(screen.getByTestId("safety-stop-lift-confirm-s1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/safety_stop_lift/lift",expect.objectContaining({data:{target_id:"s1",payload:{reason:"Vet cleared"}}}),expect.any(Object)));
});

test("a groom gets no safety-stop action", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  mockLoads();
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-more-l1"));
  await screen.findByTestId("lesson-cancel-l1");
  expect(screen.queryByTestId("lesson-safety-stop-l1")).not.toBeInTheDocument();
});
