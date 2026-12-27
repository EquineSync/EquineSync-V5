// G-150: the Lessons page offers Schedule Lesson only to someone the server lets schedule. POST /lessons needs
// training:write (admin, barn manager, trainer, or a delegation of it); a barn owner opens the page without it.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready",
  preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (f) => f() }) }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/ScheduleChangeProposalPanel", () => () => null);
jest.mock("../components/LessonRequestQueue", () => () => null);
jest.mock("../components/LessonOpeningsEditor", () => () => null);
jest.mock("../components/LessonHorseChoices", () => () => null);
// The schedule sheet, as whether it is open and which riders it would offer (so a test knows the riders have loaded).
jest.mock("../components/QuickAddSheet", () => function QuickAddSheet({ open, fields }) {
  return require("react").createElement("div", { "data-testid": "schedule-sheet", "data-open": String(Boolean(open)),
    "data-riders": (fields?.[0]?.opts || []).map((o) => o.v).join(",") });
});

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Lessons from "./Lessons";

const BARN_OWNER = { id: "owner", role: "barn_owner", barn_id: "barn" };
const ENTRY_POINTS = ["lessons-add-btn", "lessons-empty-add", "lessons-fab"];
const WITH_RIDERS = "Schedule a lesson to get the trainer's day moving.";
const NO_RIDERS = "Add a rider first, then come back to schedule their first lesson.";

function mockLoads(riders) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "reviewed" } });
    if (url === "/riders") return Promise.resolve({ data: riders });
    return Promise.resolve({ data: [] });
  });
}

async function openPage(user, { path = "/lessons", riders = [{ id: "r1", full_name: "Riley" }] } = {}) {
  useAuth.mockReturnValue({ user });
  mockLoads(riders);
  render(<MemoryRouter initialEntries={[path]}><Lessons /></MemoryRouter>);
  if (riders.length) {
    await waitFor(() => expect(screen.getByTestId("schedule-sheet")).toHaveAttribute("data-riders", riders.map((r) => r.id).join(",")));
  } else {
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/riders", expect.anything()));
    await act(async () => {});
  }
  expect(screen.getByText("No lessons scheduled")).toBeInTheDocument();
}

beforeEach(() => jest.clearAllMocks());

describe.each([
  ["a barn owner", BARN_OWNER],
  ["a barn owner with another capability delegated", { ...BARN_OWNER, delegated_capabilities: ["stall_rest:manage"] }],
])("%s, without training:write", (_, user) => {
  test("is offered none of the three schedule buttons, nor the line inviting them to schedule", async () => {
    await openPage(user);
    for (const testid of ENTRY_POINTS) expect(screen.queryByTestId(testid)).not.toBeInTheDocument();
    expect(screen.queryByText(WITH_RIDERS)).not.toBeInTheDocument();
  });

  test("with no riders yet, isn't told to add one and come back to schedule", async () => {
    await openPage(user, { riders: [] });
    expect(screen.queryByTestId("lessons-add-btn")).not.toBeInTheDocument();
    expect(screen.queryByText(NO_RIDERS)).not.toBeInTheDocument();
  });

  test("a package-purchase link with ?rider= doesn't open the schedule sheet", async () => {
    await openPage(user, { path: "/lessons?rider=r1" });
    expect(screen.getByTestId("schedule-sheet")).toHaveAttribute("data-open", "false");
  });
});

describe.each([
  ["a trainer", { id: "trainer", role: "trainer", barn_id: "barn" }],
  ["a barn owner with training:write delegated", { ...BARN_OWNER, delegated_capabilities: ["training:write"] }],
])("%s", (_, user) => {
  test("is offered all three schedule buttons and the line inviting them to schedule", async () => {
    await openPage(user);
    for (const testid of ENTRY_POINTS) expect(screen.getByTestId(testid)).toBeInTheDocument();
    expect(screen.getByTestId("lessons-add-btn")).toBeEnabled();
    expect(screen.getByText(WITH_RIDERS)).toBeInTheDocument();
    expect(screen.getByTestId("schedule-sheet")).toHaveAttribute("data-open", "false");
  });

  test("with no riders yet, is told to add one first, and the header button waits for one", async () => {
    await openPage(user, { riders: [] });
    expect(screen.getByText(NO_RIDERS)).toBeInTheDocument();
    expect(screen.getByTestId("lessons-add-btn")).toBeDisabled();
  });

  test("a package-purchase link with ?rider= opens the schedule sheet", async () => {
    await openPage(user, { path: "/lessons?rider=r1" });
    await waitFor(() => expect(screen.getByTestId("schedule-sheet")).toHaveAttribute("data-open", "true"));
  });
});
