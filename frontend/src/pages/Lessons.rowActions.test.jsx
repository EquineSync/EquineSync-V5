// G-152: a lesson row offers its actions (mark complete, undo, reschedule, substitute, cancel) only to someone the
// server lets take them: each route needs training:write (admin, barn manager, trainer, or a delegation of it). A barn
// owner opens the page without it, so their rows show no action group, read no action source and show no refusal.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready",
  preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (f) => f() }) }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/ScheduleChangeProposalPanel", () => () => null);
jest.mock("../components/LessonRequestQueue", () => () => null);
jest.mock("../components/LessonOpeningsEditor", () => () => null);
jest.mock("../components/LessonHorseChoices", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const BARN_OWNER = { id: "owner", role: "barn_owner", barn_id: "barn" };
const SCHEDULED = { id: "l1", rider_id: "r1", rider_name: "Riley", horse_id: "h1", horse_name: "Comet",
  start_time: "2026-10-01T10:00:00", status: "scheduled" };
const DONE = { ...SCHEDULED, id: "l2", completed: true };
const CANCELLED = { ...SCHEDULED, id: "l3", status: "cancelled", cancelled: true };
// The server's answer to someone without training:write who reads a row's action source.
const REFUSAL = "You do not have permission to do that.";

function mockLoads() {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) {
      return canWrite() ? Promise.resolve({ data: { source_version: "reviewed" } })
        : Promise.reject({ response: { status: 403, data: { detail: REFUSAL } } });
    }
    if (url === "/lessons") return Promise.resolve({ data: [SCHEDULED, DONE, CANCELLED] });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Riley" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    return Promise.resolve({ data: [] });
  });
}
let currentUser;
const canWrite = () => ["admin", "barn_manager", "trainer"].includes(currentUser.role)
  || (currentUser.delegated_capabilities || []).includes("training:write");

async function openPage(user) {
  currentUser = user;
  useAuth.mockReturnValue({ user });
  mockLoads();
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByTestId("lesson-l3");
}

const sourceReads = (adapter) => api.get.mock.calls.filter(([url]) => url === `/editor-sources/${adapter}`);

beforeEach(() => jest.clearAllMocks());

describe.each([
  ["a barn owner", BARN_OWNER],
  ["a barn owner with another capability delegated", { ...BARN_OWNER, delegated_capabilities: ["stall_rest:manage"] }],
])("%s, without training:write", (_, user) => {
  test("sees each lesson row with its text and status, and no action on any of them", async () => {
    await openPage(user);
    expect(screen.getByTestId("lesson-l1")).toHaveTextContent("Riley on Comet");
    expect(screen.getByTestId("lesson-l1")).toHaveTextContent("scheduled");
    expect(screen.getByTestId("lesson-l2")).toHaveTextContent("done");
    expect(screen.getByTestId("lesson-l3")).toHaveTextContent("cancelled");
    for (const id of ["l1", "l2", "l3"]) {
      for (const testid of ["complete", "reopen", "reschedule", "more"]) {
        expect(screen.queryByTestId(`lesson-${testid}-${id}`)).not.toBeInTheDocument();
      }
      expect(screen.queryByTestId(`lesson-delivery-${id}`)).not.toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: "More actions" })).not.toBeInTheDocument();
  });

  test("no row reads its action source, so no refusal and no Refresh status shows", async () => {
    await openPage(user);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses", expect.anything()));
    expect(sourceReads("lesson_completion")).toHaveLength(0);
    expect(screen.queryByText(REFUSAL)).not.toBeInTheDocument();
    expect(screen.queryByText("The current source is unavailable. Retain your inputs and retry.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Refresh status" })).not.toBeInTheDocument();
  });
});

describe.each([
  ["a trainer", { id: "trainer", role: "trainer", barn_id: "barn" }],
  ["a barn manager", { id: "manager", role: "barn_manager", barn_id: "barn" }],
  ["a barn owner with training:write delegated", { ...BARN_OWNER, delegated_capabilities: ["training:write"] }],
])("%s", (_, user) => {
  test("is offered mark complete, reschedule and the more-actions menu on a scheduled lesson, and undo on a done one", async () => {
    await openPage(user);
    expect(await screen.findByTestId("lesson-complete-l1")).toBeInTheDocument();
    expect(screen.getByTestId("lesson-reschedule-l1")).toBeInTheDocument();
    expect(screen.getByTestId("lesson-reopen-l2")).toBeInTheDocument();
    expect(screen.queryByTestId("lesson-complete-l3")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("lesson-more-l1"));
    const menu = screen.getByTestId("lesson-more-menu-l1");
    expect(within(menu).getByTestId("lesson-substitute-l1")).toBeInTheDocument();
    expect(within(menu).getByTestId("lesson-cancel-l1")).toBeInTheDocument();
  });

  test("the rows read their action source and show no refusal", async () => {
    await openPage(user);
    await waitFor(() => expect(sourceReads("lesson_completion").length).toBeGreaterThan(0));
    expect(screen.queryByText(REFUSAL)).not.toBeInTheDocument();
  });
});
