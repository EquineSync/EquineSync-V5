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
let matching;   // the server's count of every open visit of the same read, when it gives one
// What GET /dashboard/summary answers.
let summary;
// R003-3: the barn's day, with one task assigned to the manager viewing.
const TODAY = { timezone: "UTC", local_date: "2026-10-21", groups: { due_now: [
  { id: "mine", title: "Synthetic mine", status: "due", scheduled_at: START, assignee_user_id: "synthetic-manager" }] } };
const settle = async () => { await act(async () => {}); };

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(START));
  mockActor = { id: "synthetic-manager", role: "barn_manager", barn_id: "synthetic-barn" };
  items = [];
  matching = undefined;
  summary = { total_horses: 2 };
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return Promise.resolve({ data: { items, ...(matching === undefined ? {} : { matching }) } });
    if (path === "/dashboard/summary") return Promise.resolve({ data: summary });
    if (path === "/onboarding/steps") return Promise.resolve({ data: { steps: [] } });
    if (path === "/onboarding/progress") return Promise.resolve({ data: { completed: false, percent: 40, steps: {} } });
    if (path === "/subscriptions/me") return Promise.resolve({ data: {} });
    // R003-2b: the readiness panel reads each area's own source; here nothing is configured.
    if (path === "/dashboard/readiness") return Promise.resolve({ data: { as_of: START, areas: {
      billing: { state: "unavailable", words: "Payout setup not finished", source: "stripe_connect", as_of: START },
      documents: { state: "unavailable", words: "Not set up", source: "docusign", as_of: START },
      permissions: { state: "unavailable", words: "Not tracked yet", source: "platform", as_of: START } }, counts: {} } });
    // R003-3: the viewer's own day.
    if (path === "/tasks/today") return Promise.resolve({ data: TODAY });
    if (path === "/lessons") return Promise.resolve({ data: [] });
    if (path === "/messages/unread-summary") return Promise.resolve({ data: { count: 0, latest: [], as_of: START } });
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
  expect(t1.querySelector("[data-tone]")).toHaveAttribute("data-tone", "warning");
  expect(t2).toHaveTextContent("Upcoming");
  expect(t2).not.toHaveTextContent("Overdue");
  // Action needed first.
  expect(t1.compareDocumentPosition(t2) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("AC003: the care read asks the server for open vet, farrier and rehab visits up to a week ahead, with no lower date bound", async () => {
  await show();
  const [, config] = api.get.mock.calls.find(([path]) => path === "/tasks");
  expect(config.params).toEqual({ categories: "vet,farrier,rehab", open_only: true, order: "urgency", end: "2026-10-28T12:00:00.000Z", limit: 200 });
});

// R003-2a (lead, 22 Nov 2026): "The "and N more" line on the care card". The server counts every open visit of the
// same read (fence included); the card shows four and says how many more there are.
test("the card says how many more open visits there are than it shows", async () => {
  items = ["a", "b", "c", "d", "e", "f"].map((id, n) => task(id, "scheduled", `2026-10-2${2 + n}T13:00:00.000Z`));
  matching = 9;
  await show();
  const card = screen.getByTestId("upcoming-care-card");
  expect(card.querySelectorAll("[data-testid^='care-visit-']")).toHaveLength(4);
  expect(within(card).getByTestId("care-visits-more")).toHaveTextContent("and 5 more open visits");
});

test("no 'more' line when every open visit is shown", async () => {
  items = [task("a", "scheduled", "2026-10-22T13:00:00.000Z")];
  matching = 1;
  await show();
  expect(screen.queryByTestId("care-visits-more")).toBeNull();
});

test("no 'more' line when the server gives no count: the card never guesses one", async () => {
  items = ["a", "b", "c", "d", "e", "f"].map((id, n) => task(id, "scheduled", `2026-10-2${2 + n}T13:00:00.000Z`));
  matching = undefined;
  await show();
  expect(screen.queryByTestId("care-visits-more")).toBeNull();
});

test("one more is said in the singular", async () => {
  items = ["a", "b", "c", "d", "e"].map((id, n) => task(id, "scheduled", `2026-10-2${2 + n}T13:00:00.000Z`));
  matching = 5;
  await show();
  expect(screen.getByTestId("care-visits-more")).toHaveTextContent("and 1 more open visit");
  expect(screen.getByTestId("care-visits-more")).not.toHaveTextContent("visits");
});

test("an overdue visit comes first even when it was booked after one that is due now, and both before upcoming", async () => {
  items = [
    task("up", "scheduled", "2026-10-21T13:00:00.000Z"),
    task("late", "overdue", "2026-10-21T11:30:00.000Z"),
    task("now", "due", "2026-10-21T11:00:00.000Z"),
  ];
  const card = await show();
  const order = [...card.getAllByTestId(/care-visit-/)].map((row) => row.dataset.testid);
  expect(order).toEqual(["care-visit-late", "care-visit-now", "care-visit-up"]);
  expect(card.getByTestId("care-visit-now")).toHaveTextContent("Due now");
});

test("a visit due now comes before an upcoming one even when it was booked later", async () => {
  items = [task("up", "scheduled", "2026-10-21T13:00:00.000Z"), task("now", "due", "2026-10-21T15:00:00.000Z")];
  const card = await show();
  const order = [...card.getAllByTestId(/care-visit-/)].map((row) => row.dataset.testid);
  expect(order).toEqual(["care-visit-now", "care-visit-up"]);
});

test("a state the card doesn't know reads as open, never as upcoming", async () => {
  items = [task("odd", "pending", "2026-10-22T13:00:00.000Z")];
  const card = await show();
  expect(card.getByTestId("care-visit-odd")).toHaveTextContent("Open");
  expect(card.getByTestId("care-visit-odd")).not.toHaveTextContent("Upcoming");
});

test("a visit started and not finished is work in hand, never upcoming", async () => {
  items = [task("up", "scheduled", "2026-10-21T13:00:00.000Z"), task("hand", "in_progress", "2026-10-21T14:00:00.000Z")];
  const card = await show();
  expect(card.getByTestId("care-visit-hand")).toHaveTextContent("In progress");
  expect(card.getByTestId("care-visit-hand")).not.toHaveTextContent("Upcoming");
  const order = [...card.getAllByTestId(/care-visit-/)].map((row) => row.dataset.testid);
  expect(order).toEqual(["care-visit-hand", "care-visit-up"]);
});

test("done, skipped and cancelled visits stay out, overdue or not", async () => {
  items = [task("a", "completed", "2026-10-20T08:00:00.000Z"), task("b", "skipped", "2026-10-20T09:00:00.000Z"),
    task("c", "cancelled", "2026-10-22T09:00:00.000Z")];
  const card = await show();
  expect(card.queryByTestId(/care-visit-/)).not.toBeInTheDocument();
  expect(card.getByText(/No overdue vet, farrier or rehab visits, and none in the next 7 days/)).toBeInTheDocument();
});

test("Today first: the day's work comes before the setup card, the proof panel and readiness; the owner to-do sits with Attention", async () => {
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return Promise.resolve({ data: { items } });
    if (path === "/dashboard/summary") return Promise.resolve({ data: { total_horses: 2 } });
    if (path === "/onboarding/steps") return Promise.resolve({ data: { steps: [{ id: "horses", title: "Horses" }] } });
    if (path === "/onboarding/progress") return Promise.resolve({ data: { completed: false, percent: 40, steps: {},
      owner_needed: [{ horse_id: "h1", name: "Synthetic horse" }] } });
    if (path === "/subscriptions/me") return Promise.resolve({ data: {} });
    // R003-2b: the readiness panel reads each area's own source; here nothing is configured.
    if (path === "/dashboard/readiness") return Promise.resolve({ data: { as_of: START, areas: {
      billing: { state: "unavailable", words: "Payout setup not finished", source: "stripe_connect", as_of: START },
      documents: { state: "unavailable", words: "Not set up", source: "docusign", as_of: START },
      permissions: { state: "unavailable", words: "Not tracked yet", source: "platform", as_of: START } }, counts: {} } });
    if (path === "/tasks/today") return Promise.resolve({ data: TODAY });
    if (path === "/lessons") return Promise.resolve({ data: [] });
    if (path === "/messages/unread-summary") return Promise.resolve({ data: { count: 0, latest: [], as_of: START } });
    throw new Error(`Unexpected GET ${path}`);
  });
  await show();
  const after = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const today = screen.getByText("Today · Feed, Medications, Lessons, Stall Rest");
  const care = screen.getByTestId("upcoming-care-card");
  const attention = screen.getByText("Attention · Alerts");
  // R003-3: the viewer's own day is part of Today, before setup and readiness.
  const mine = screen.getByTestId("today-for-you");
  expect(within(mine).getByTestId("assigned-task-mine")).toHaveTextContent("Due now");
  expect(after(today, mine)).toBe(true);
  for (const later of [screen.getByTestId("setup-checklist-card"), screen.getByTestId("facility-proof-snapshot"),
    screen.getByTestId("facility-readiness-panel")]) {
    expect(after(today, later)).toBe(true);
    expect(after(care, later)).toBe(true);
    expect(after(mine, later)).toBe(true);
  }
  const ownerNeeded = screen.getByTestId("dashboard-owner-needed");
  expect(after(attention, ownerNeeded)).toBe(true);
  expect(after(ownerNeeded, screen.getByTestId("setup-checklist-card"))).toBe(true);
});

// FF-01-R003 (the lead, 28 Nov 2026): the heading over the four tiles has "to say what the tiles count", and the tiles
// are not widened. They count today's feed still to do, medications due, lessons and horses on stall rest, and the
// heading names those four. They were headed "Right Now" and "Immediate Tasks", and they are neither. Not "Care"
// either (the lead's ruling): "care is wider than feed, medications and stall rest (turnout and stall tasks are care
// too), so a row of zeros under "Care" would over-claim again".
test("the heading over the four tiles names the four things they count", async () => {
  summary = { total_horses: 2, feed_pending: 3, feed_today_total: 5, meds_due: 2, meds_missed: 0, lessons_today: 4,
    stall_rest: 1, active_injuries: 0 };
  await show();
  const heading = screen.getByText("Today · Feed, Medications, Lessons, Stall Rest");
  expect(screen.queryByText(/Right Now/)).toBeNull();
  expect(screen.queryByText(/Immediate Tasks/)).toBeNull();
  expect(screen.queryByText(/Care and Lessons/)).toBeNull();
  const after = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const next = screen.getByText("Daily Care · Workflows");
  // The same four tiles, each with its own label and its own figure from the summary.
  const tiles = [["tile-feed", "Feed pending", "3"], ["tile-meds", "Medications due", "2"],
    ["tile-lessons", "Lessons today", "4"], ["tile-stall", "Stall rest", "1"]];
  expect(screen.getAllByTestId(/^tile-/).map((tile) => tile.dataset.testid)).toEqual(tiles.map(([testid]) => testid));
  for (const [testid, label, value] of tiles) {
    const tile = screen.getByTestId(testid);
    expect(after(heading, tile)).toBe(true);
    expect(after(tile, next)).toBe(true);
    expect(tile).toHaveTextContent(label);
    expect(within(tile).getByText(value)).toBeInTheDocument();
  }
});

// The lead (28 Nov 2026): "Let the heading wrap; that is better than a short heading that is not true." A test here has
// no layout, so this holds only the two classes the wrap rests on: the shared eyebrow keeps its text on one line
// (whitespace-nowrap), so this heading's own words carry whitespace-normal, and the "Open Today's Tasks" link beside them
// keeps its width (shrink-0) so the words wrap, not the link. The widths themselves are checked by eye.
test("the heading's words may wrap and the Open Today's Tasks link beside them keeps its width", async () => {
  await show();
  const heading = screen.getByText("Today · Feed, Medications, Lessons, Stall Rest");
  expect(heading).toHaveClass("whitespace-normal");
  const row = heading.closest(".section-eyebrow");
  const link = within(row).getByRole("link", { name: "Open Today's Tasks" });
  expect(link).toHaveAttribute("href", "/today");
  expect(link).toHaveClass("shrink-0");
});

test("the readiness panel's header makes no green ready claim from finished setup steps (the tiles are R003-2)", () => {
  render(<FacilityReadinessPanel progress={{ completed: true, percent: 100, steps: {} }} steps={[]} />);
  const panel = screen.getByTestId("facility-readiness-panel");
  expect(panel).not.toHaveTextContent(/setup complete/i);
  const pill = within(panel).getByText("Setup steps finished");
  expect(pill.closest("[data-tone]")).toHaveAttribute("data-tone", "neutral");
});
