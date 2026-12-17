// The manual reschedule (founder 2026-10-31T13:33Z): when availability cannot be confirmed the
// move goes ahead and the trainer is warned; a refused time shows its message.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../hooks/useProtectedDraft",()=>({__esModule:true,default:()=>({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:f=>f()})}));
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const lesson = { id: "l1", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet", start_time: "2099-10-01T10:00:00Z", duration_min: 45, status: "scheduled" };

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "t1", role: "trainer" } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "reviewed" } });
    if (url === "/lessons") return Promise.resolve({ data: [lesson] });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley", minor_status: "adult" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    return Promise.resolve({ data: [] });
  });
});

async function reschedule() {
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-reschedule-l1"));
  await userEvent.click(screen.getByTestId("lesson-reschedule-submit"));
}

test("a move that could not confirm availability goes ahead with a warning", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { request_id: body.request_id, adapter: "lesson_action", action: "reschedule",
    state: "completed", result: { ok: true, id: "l1", status: "scheduled", conflict_warnings: ["participant_availability_unknown"] } } }));
  await reschedule();
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining("could not be confirmed")));
});

// Founder 18 Nov 2026 ("Q4 warn"): a staff move whose horse or rider has an active safety stop goes ahead, with a warning.
test("a move whose horse has an active safety stop goes ahead and says so", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { request_id: body.request_id, adapter: "lesson_action", action: "reschedule",
    state: "completed", result: { ok: true, id: "l1", status: "scheduled", safety_stop_warnings: [{ subject: "horse", state: "stopped" }] } } }));
  await reschedule();
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(
    "Lesson moved, but its horse has an active safety stop. Check the stop before the lesson."));
});

test("a clear move shows no warning", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { request_id: body.request_id, adapter: "lesson_action", action: "reschedule",
    state: "completed", result: { ok: true, id: "l1", status: "scheduled" } } }));
  await reschedule();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/lesson_action/reschedule", expect.anything(), expect.anything()));
  expect(toast.warning).not.toHaveBeenCalled();
});
