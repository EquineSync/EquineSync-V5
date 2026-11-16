import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
// FF-10-R003 / C58: the Medications screen also lists its categories' still-open tasks from earlier days, taken from
// the same list Today shows (/tasks/today), so a late dose can be recorded where Today sends it. Today's own list never
// depends on that read.
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "groom", role: "groom", barn_id: "barn" } }) }));
jest.mock("./api", () => ({ ...jest.requireActual("./api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("./taskSync", () => ({
  enqueueComplete: jest.fn(), enqueueSkip: jest.fn(), getPendingForTask: jest.fn(() => []),
  reconcileTurnoutForTask: jest.fn(), newClientCompletionId: jest.fn(() => "k"),
  subscribeSyncState: (fn) => { fn([]); return () => {}; },
}));
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
import { api } from "./api";
import { getPendingForTask } from "./taskSync";
import { useEngineTasksToday } from "./engineTasks";

const at = (daysAgo, hour = 9) => { const d = new Date(); d.setDate(d.getDate() - daysAgo); d.setHours(hour, 0, 0, 0); return d.toISOString(); };
const task = (id, category, scheduled_at, status = "overdue") => ({ id, category, title: id, status, scheduled_at, linked_horse_ids: [] });

const Show = ({ withEarlierOpen }) => {
  const { tasks, earlierError } = useEngineTasksToday(["medication"], { withEarlierOpen });
  return <div><div data-testid="ids">{tasks.map((t) => t.id).join(",")}</div>{earlierError && <div>earlier failed</div>}</div>;
};

let todayRead;
beforeEach(() => {
  jest.clearAllMocks();
  getPendingForTask.mockImplementation(() => []);
  todayRead = () => Promise.resolve({ data: { groups: {
    overdue_critical: [task("late", "medication", at(1)), task("hay-late", "feed", at(1))],
    due_now: [task("now", "medication", at(0, 8), "due"), task("late", "medication", at(1))],   // a repeat of "late"
  } } });
  api.get.mockImplementation((url) => {
    if (url === "/care/instruction-reviews/mine") return Promise.reject({ response: { status: 404 } });
    if (url === "/horses") return Promise.resolve({ data: [] });
    if (url.startsWith("/tasks?category=medication")) return Promise.resolve({ data: { items: [task("now", "medication", at(0, 8), "due")] } });
    if (url === "/tasks/today") return todayRead();
    return Promise.reject({ response: { status: 404 } });
  });
});

const show = async (withEarlierOpen) => {
  await act(async () => { render(<MemoryRouter><Show withEarlierOpen={withEarlierOpen} /></MemoryRouter>); });
  return screen.getByTestId("ids").textContent.split(",").filter(Boolean);
};

test("earlier days' open tasks of these categories are added once, today's are not repeated", async () => {
  // earliest first; not the feed task, not today's "now" twice, "late" once
  expect(await show(true)).toEqual(["late", "now"]);
});

test("a screen that doesn't ask never reads Today's list", async () => {
  expect(await show(false)).toEqual(["now"]);
  expect(api.get).not.toHaveBeenCalledWith("/tasks/today", expect.anything());
});

test("when the earlier read fails, today's list stands and the failure is said", async () => {
  todayRead = () => Promise.reject(new Error("timeout"));
  expect(await show(true)).toEqual(["now"]);
  expect(screen.getByText("earlier failed")).toBeInTheDocument();
});
