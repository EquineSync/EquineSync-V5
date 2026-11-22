// FF-01-R003 / FF-01-AC003 (part 1): "Show Today first: action-needed work, schedule, assigned tasks and scoped
// communication, each with actual domain due state. ... never infer operational readiness from setup completeness."
// AC003: "Given Two tasks: T1 overdue by its own rule and T2 upcoming ... Then T1 appears action needed; T2 upcoming".
// The task engine decides "overdue" itself (task_engine._derive_status: past window_end and not completed).
import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import FacilityReadinessPanel from "../components/FacilityReadinessPanel";
import { api } from "../lib/api";

let mockActor;
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "synthetic-barn" },
  sessionIdentity: { version: () => 1, get: () => ({ userId: "synthetic-manager", barnId: "synthetic-barn" }), credentialsCurrent: () => true },
  parseDate: (value) => new Date(value),
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({ __esModule: true, default: () => null, walkthroughSeen: () => true }));

const START = "2026-10-21T12:00:00.000Z";
const task = (id, status, scheduled_at, extra = {}) => ({ id, title: `Synthetic ${id}`, category: "farrier", status, scheduled_at, ...extra });
let items;
const settle = async () => { await act(async () => {}); };

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(START));
  mockActor = { id: "synthetic-manager", role: "barn_manager", barn_id: "synthetic-barn" };
  items = [];
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return Promise.resolve({ data: { items } });
    if (path === "/dashboard/summary") return Promise.resolve({ data: { total_horses: 2 } });
    if (path === "/onboarding/steps") return Promise.resolve({ data: { steps: [] } });
    if (path === "/onboarding/progress") return Promise.resolve({ data: { completed: false, percent: 40, steps: {} } });
    if (path === "/subscriptions/me") return Promise.resolve({ data: {} });
    throw new Error(`Unexpected GET ${path}`);
  });
});
afterEach(() => { jest.useRealTimers(); });

async function show() {
  render(<MemoryRouter><Dashboard /></MemoryRouter>);
  await settle(); await settle();
  return within(await screen.findByTestId("upcoming-care-card"));
}

test("AC003: a visit overdue by its own rule shows as needing action, before an upcoming one shown as upcoming", async () => {
  items = [
    task("t2", "scheduled", "2026-10-22T12:00:00.000Z", { category: "vet" }),
    task("t1", "overdue", "2026-10-21T08:00:00.000Z"),
  ];
  const card = await show();
  const t1 = card.getByTestId("care-visit-t1");
  const t2 = card.getByTestId("care-visit-t2");
  expect(t1).toHaveTextContent("Overdue · needs action");
  expect(t2).toHaveTextContent("Upcoming");
  expect(t2).not.toHaveTextContent("Overdue");
  // Action needed first.
  expect(t1.compareDocumentPosition(t2) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("AC003: the care read reaches back a week, so this morning's missed visit is not dropped for starting before now", async () => {
  await show();
  const [, config] = api.get.mock.calls.find(([path]) => path === "/tasks");
  expect(config.params.start).toBe("2026-10-14T12:00:00.000Z");
  expect(config.params.end).toBe("2026-10-28T12:00:00.000Z");
});

test("a visit whose window is open now shows as due now", async () => {
  items = [task("t3", "due", "2026-10-21T11:00:00.000Z")];
  const card = await show();
  expect(card.getByTestId("care-visit-t3")).toHaveTextContent("Due now");
});

test("done, skipped and cancelled visits stay out, overdue or not", async () => {
  items = [task("a", "completed", "2026-10-20T08:00:00.000Z"), task("b", "skipped", "2026-10-20T09:00:00.000Z"),
    task("c", "cancelled", "2026-10-22T09:00:00.000Z")];
  const card = await show();
  expect(card.queryByTestId(/care-visit-/)).not.toBeInTheDocument();
  expect(card.getByText(/No overdue or upcoming vet, farrier or rehab visits this week/)).toBeInTheDocument();
});

test("Today first: the day's work comes before setup and readiness", async () => {
  await show();
  const today = screen.getByText("Right Now · Immediate Tasks");
  const readiness = screen.getByTestId("facility-readiness-panel");
  expect(today.compareDocumentPosition(readiness) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByTestId("upcoming-care-card").compareDocumentPosition(readiness) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("finished setup steps are not called readiness, and carry no green ready claim", () => {
  render(<FacilityReadinessPanel progress={{ completed: true, percent: 100, steps: {} }} steps={[]} />);
  const panel = screen.getByTestId("facility-readiness-panel");
  expect(panel).not.toHaveTextContent(/setup complete/i);
  const pill = within(panel).getByText("Setup steps finished");
  expect(pill.closest("[data-tone]")).toHaveAttribute("data-tone", "neutral");
});
