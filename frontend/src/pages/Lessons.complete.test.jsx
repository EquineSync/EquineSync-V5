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

jest.mock("../hooks/useProtectedDraft",()=>({__esModule:true,default:()=>({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:f=>f()})}));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const scheduled = { id: "l1", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet", start_time: "2026-10-01T10:00:00", status: "scheduled" };
const done = { ...scheduled, id: "l2", completed: true };

function mockLoads(lessons) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"reviewed"}});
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
  expect(api.post).toHaveBeenCalledWith("/editor-commands/lesson_completion/complete", expect.objectContaining({context:expect.objectContaining({subject_id:"l1",record_id:"l1"}),data:{target_id:"l1",payload:{}}}), expect.objectContaining({_expectedBarn:null}));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/lessons",expect.any(Object)));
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
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/lesson_action/reschedule", expect.objectContaining({data:{target_id:"l1",payload:expect.objectContaining({duration_min:60,reason:null})}}),expect.any(Object)));
  const body = api.post.mock.calls.find((c) => c[0] === "/editor-commands/lesson_action/reschedule")[1].data.payload;
  expect(new Date(body.start_time).getTime()).toBe(new Date("2026-10-02T15:30").getTime());
});

test("a completed lesson offers Undo, which reopens it", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads([done]);
  api.post.mockResolvedValue({ data: { ...done, completed: false } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("lesson-reopen-l2"));
  expect(api.post).toHaveBeenCalledWith("/editor-commands/lesson_completion/reopen", expect.objectContaining({context:expect.objectContaining({subject_id:"l2",record_id:"l2"}),data:{target_id:"l2",payload:{}}}), expect.objectContaining({_expectedBarn:null}));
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

test("the assigned trainer saves a coverage choice before separately marking delivery", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer", id: "t1" } });
  mockLoads([{ ...scheduled, trainer_id: "t1", can_choose_coverage: true }]);
  const load = api.get.getMockImplementation();
  const options = [{ source: "allowance", token: "a" }, { source: "package", token: "p" }];
  let saved = false;
  api.get.mockImplementation((url, ...args) => url === "/lessons/l1/coverage-choice"
    ? Promise.resolve({data: {revision: saved ? "v2" : "v1", options, selected: saved ? "package" : null}})
    : load(url, ...args));
  api.post.mockImplementation(async (url, body) => {
    if (url !== "/lessons/l1/coverage-choice") throw new Error("Unexpected write");
    expect(body).toEqual({revision: "v1", token: "p"});
    saved = true;
    return {data: {revision: "v2", options, selected: "package"}};
  });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await userEvent.click(await screen.findByRole("button", {name: "Choose coverage"}));
  await userEvent.selectOptions(await screen.findByLabelText("Coverage for this lesson"), "p");
  await userEvent.click(screen.getByRole("button", {name: "Save coverage"}));
  expect(await screen.findByText("Saved coverage: Package credit")).toBeInTheDocument();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual(["/lessons/l1/coverage-choice"]);
  expect(screen.getByTestId("lesson-complete-l1")).toBeInTheDocument();
});
