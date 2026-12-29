// G1 A16 (V5F-073): a trainer raises a safety stop from a lesson; a manager lifts it.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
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

function mockLoads({ stops = [], stopsStatus = null, recordFlags = { flags: [], truncated: false }, recordFlagsStatus = null, recordFlagsPromise = null, lessons = [lesson] } = {}) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"reviewed"}});
    if (url === "/lessons") return Promise.resolve({ data: lessons });
    if (url === "/safety-stops") return stopsStatus ? Promise.reject({ response: { status: stopsStatus } }) : Promise.resolve({ data: stops });
    if (url === "/safety-stops/record-flags") {
      if (recordFlagsPromise) return recordFlagsPromise;
      return recordFlagsStatus ? Promise.reject({ response: { status: recordFlagsStatus } }) : Promise.resolve({ data: recordFlags });
    }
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

// G-152: a groom holds no training:write, so the lesson row shows no action group at all, the safety stop among them.
test("a groom gets no safety-stop action", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  mockLoads();
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("lesson-l1");
  expect(screen.queryByTestId("lesson-more-l1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("lesson-safety-stop-l1")).not.toBeInTheDocument();
});

// Lead 19 Nov 2026 (after #1575): a horse's or rider's own stop marks show on the card with their own words.
test("a horse marked as stopped on its record shows on the card and badges its lesson; an unreadable rider only shows", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads({ recordFlags: { truncated: true, flags: [
    { subject_type: "horse", subject_id: "h1", subject_name: "Comet", reasons: ["marked_stopped", "suitability_blocked"] },
    { subject_type: "rider", subject_id: "r9", subject_name: "Robin", reasons: ["status_unreadable"] },
  ] } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  const horse = await screen.findByTestId("safety-stop-record-h1");
  expect(horse).toHaveTextContent("Comet (horse)");
  expect(horse).toHaveTextContent("Marked as stopped on its record.");
  expect(horse).toHaveTextContent("Its record's suitability is “blocked”.");
  expect(screen.getByTestId("safety-stop-record-r9")).toHaveTextContent("Its record's safety status can't be read.");
  // Nothing in the app clears these marks, so the note points to support (lead, 19 Nov), never to "lifting" them here.
  const note = screen.getByTestId("safety-stop-record-flags-note");
  expect(note).toHaveTextContent("Set on the record itself, not raised as a stop here. A booking refuses them and a staff move "
    + "warns. They can't be cleared in the app; EquineSync support can clear one.");
  expect(screen.getByRole("link", { name: "EquineSync support" })).toHaveAttribute("href", "/support");
  expect(note).not.toHaveTextContent("lifted");
  expect(screen.getByTestId("safety-stop-record-flags-truncated")).toBeInTheDocument();
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
  expect(screen.getByTestId("lesson-safety-stop-badge-l1")).toBeInTheDocument();
});

test("an unreadable record elsewhere badges nothing, and with no stops and no marked records the card says so", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads({ recordFlags: { flags: [{ subject_type: "rider", subject_id: "r9", subject_name: "Robin", reasons: ["status_unreadable"] }] } });
  const { unmount } = render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("safety-stop-record-r9");
  expect(screen.queryByTestId("lesson-safety-stop-badge-l1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
  unmount();
  mockLoads();
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("safety-stops-empty")).toHaveTextContent("No active safety stops.");
  expect(screen.queryByTestId("safety-stop-record-flags")).not.toBeInTheDocument();
});

// CodeRabbit on #1576: a failed read is never shown as "none"; a refusal (outside the barn lead) shows nothing.
test("a failed read of the record marks says so, offers a retry, and never says there are no stops", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads({ recordFlagsStatus: 500 });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("safety-stop-record-flags-failed")).toHaveTextContent(
    "Horses and riders marked as stopped on their own record couldn't be loaded.");
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
  mockLoads({ recordFlags: { flags: [{ subject_type: "horse", subject_id: "h1", subject_name: "Comet", reasons: ["marked_stopped"] }] } });
  await userEvent.click(screen.getByTestId("safety-stop-record-flags-retry"));
  expect(await screen.findByTestId("safety-stop-record-h1")).toBeInTheDocument();
  expect(screen.queryByTestId("safety-stop-record-flags-failed")).not.toBeInTheDocument();
});

test("a refused read (403) shows no failure and no marks", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads({ recordFlagsStatus: 403 });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await waitFor(() => expect(screen.queryByTestId("safety-stops-loading")).not.toBeInTheDocument());
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
  expect(screen.queryByTestId("safety-stop-record-flags-failed")).not.toBeInTheDocument();
});

test("the badge reads the lesson's substitute horse, not the one it replaced", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  const substituted = { ...lesson, substitute_horse_id: "h2" };
  mockLoads({ lessons: [substituted], recordFlags: { flags: [
    { subject_type: "horse", subject_id: "h1", subject_name: "Comet", reasons: ["marked_stopped"] }] } });
  const { unmount } = render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("safety-stop-record-h1");
  expect(screen.queryByTestId("lesson-safety-stop-badge-l1")).not.toBeInTheDocument();  // h1 no longer rides it
  unmount();
  mockLoads({ lessons: [substituted], recordFlags: { flags: [
    { subject_type: "horse", subject_id: "h2", subject_name: "Dash", reasons: ["marked_stopped"] }] } });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("safety-stop-record-h2");
  expect(screen.getByTestId("lesson-safety-stop-badge-l1")).toBeInTheDocument();
});


test("pending record marks never say there are no stops, then show the marked horse when read", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  let resolveRecordFlags;
  const recordFlagsPromise = new Promise(resolve => { resolveRecordFlags = resolve; });
  mockLoads({ recordFlagsPromise });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/safety-stops/record-flags", expect.any(Object)));
  expect(screen.getByTestId("safety-stops-loading")).toBeInTheDocument();
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
  await act(async () => resolveRecordFlags({ data: { flags: [
    { subject_type: "horse", subject_id: "h1", subject_name: "Comet", reasons: ["marked_stopped"] }], truncated: false } }));
  expect(await screen.findByTestId("safety-stop-record-h1")).toHaveTextContent("Comet");
  expect(screen.queryByTestId("safety-stops-loading")).not.toBeInTheDocument();
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
});

test("a failed stops-list read says so instead of showing no stops, and can be retried", async () => {
  useAuth.mockReturnValue({ user: { role: "trainer" } });
  mockLoads({ stopsStatus: 500 });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("safety-stops-failed")).toHaveTextContent("Safety stops couldn't be loaded.");
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
  mockLoads();
  await userEvent.click(screen.getByTestId("safety-stops-retry"));
  expect(await screen.findByTestId("safety-stops-empty")).toBeInTheDocument();
  expect(screen.queryByTestId("safety-stops-failed")).not.toBeInTheDocument();
});

// G-152: the card is left out only when both reads are refused (403); a failed read keeps it, with its error and retry.
test("with both reads refused, the Safety Stops card is not shown", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  mockLoads({ stopsStatus: 403, recordFlagsStatus: 403 });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/safety-stops/record-flags", expect.any(Object)));
  await waitFor(() => expect(screen.queryByTestId("safety-stops-card")).not.toBeInTheDocument());
  expect(screen.queryByText("Safety Stops")).not.toBeInTheDocument();
  expect(screen.getByText("Riders")).toBeInTheDocument();
});

test.each([
  ["the stops list refused and the record marks failed", { stopsStatus: 403, recordFlagsStatus: 500 },
    "safety-stop-record-flags-failed", "safety-stop-record-flags-retry"],
  ["the record marks refused and the stops list failed", { stopsStatus: 500, recordFlagsStatus: 403 },
    "safety-stops-failed", "safety-stops-retry"],
])("with %s, the card stays with its error and a retry", async (_, statuses, failed, retry) => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  mockLoads(statuses);
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId(failed)).toBeInTheDocument();
  expect(screen.getByTestId("safety-stops-card")).toBeInTheDocument();
  expect(screen.getByTestId(retry)).toBeInTheDocument();
  expect(screen.queryByTestId("safety-stops-empty")).not.toBeInTheDocument();
});

test("with both reads answered, the card shows as before", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  mockLoads();
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  expect(await screen.findByTestId("safety-stops-empty")).toHaveTextContent("No active safety stops.");
  expect(screen.getByTestId("safety-stops-card")).toHaveTextContent("Safety Stops");
});
