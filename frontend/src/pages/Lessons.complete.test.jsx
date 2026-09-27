// F-25-8 (27 Sep 2026): a trainer marks a lesson complete from the Lessons
// page; the route spends a package credit when one is active.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const scheduled = { id: "l1", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet", start_time: "2026-10-01T10:00:00", status: "scheduled" };
const done = { ...scheduled, id: "l2", completed: true };

function mockLoads(lessons) {
  api.get.mockImplementation((url) => {
    if (url === "/lessons") return Promise.resolve({ data: lessons });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley", minor_status: "adult" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    return Promise.resolve({ data: [] });
  });
}

test("a trainer marks a scheduled lesson complete in one click and the list reloads", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([scheduled]);
  api.post.mockResolvedValue({ data: { ...scheduled, completed: true, lesson_credits_remaining: 0 } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-complete-l1"));
  expect(api.post).toHaveBeenCalledWith("/lessons/l1/complete", {});
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/lessons"));
});

test("a completed lesson offers no Mark complete button", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([done]);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByText("done");
  expect(screen.queryByTestId("lesson-complete-l2")).toBeNull();
});


test("a scheduled lesson offers Reschedule and the sheet posts the new time", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([scheduled]);
  api.post.mockResolvedValue({ data: { ...scheduled, start_time: "2026-10-02T15:30:00" } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-reschedule-l1"));
  expect(screen.getByTestId("lesson-reschedule-sheet")).toBeInTheDocument();
  const start = screen.getByTestId("lesson-reschedule-start");
  expect(start.value).toBe("2026-10-01T10:00");
  await userEvent.clear(start);
  await userEvent.type(start, "2026-10-02T15:30");
  await userEvent.click(screen.getByTestId("lesson-reschedule-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons/l1/reschedule", expect.objectContaining({ duration_min: 60, reason: null })));
  const body = api.post.mock.calls.find((c) => c[0] === "/lessons/l1/reschedule")[1];
  expect(new Date(body.start_time).getTime()).toBe(new Date("2026-10-02T15:30").getTime());
});

test("a completed lesson offers Undo, which reopens it", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([done]);
  api.post.mockResolvedValue({ data: { ...done, completed: false } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-reopen-l2"));
  expect(api.post).toHaveBeenCalledWith("/lessons/l2/reopen", {});
});

test("Substitute, Cancel and Safety stop live in the More menu, not on the row", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([scheduled]);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("lesson-complete-l1");
  expect(screen.queryByTestId("lesson-cancel-l1")).toBeNull();
  await userEvent.click(screen.getByTestId("lesson-more-l1"));
  expect(screen.getByTestId("lesson-cancel-l1")).toBeInTheDocument();
  expect(screen.getByTestId("lesson-substitute-l1")).toBeInTheDocument();
  expect(screen.getByTestId("lesson-safety-stop-l1")).toBeInTheDocument();
});

test("a rider query parameter opens the schedule sheet for that rider", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([scheduled]);
  render(<MemoryRouter initialEntries={["/lessons?rider=r1"]}><Lessons /></MemoryRouter>);
  await screen.findByTestId("lesson-complete-l1");
  await waitFor(() => expect(document.querySelector('[data-testid="quick-add-sheet"], [role="dialog"]') || screen.queryByText(/Schedule lesson/)).toBeTruthy());
});
