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
