// FF-01-R004 part 2 (R004-2). The requirement: "The search categories are Horses, People, Work/Schedule, Documents and
// Messages. Each uses eligible projections and returns a type, a permitted label and a context." The lead's rulings
// (22 Nov 2026, 23:05Z): Work/Schedule and Documents are added, titles only; "Open Messages" for the roles that can
// open /messaging, with no query and outside the results; family documents from the active barn only, never the
// withheld count; certificates are out; 3 per category, 8 overall; and (RQ5) a role gets a category only if it can
// open that category's page, while a category that doesn't apply is absent, never "could not be searched".
import React from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "barn-a" },
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const HORSES = "/horses";
const OWNERS = "/owners";
const RIDERS = "/riders";
const TODAY = "/tasks/today";
const LESSONS = "/my-lessons";
const UPCOMING = "/owner/upcoming";
const HEALTH_DOCS = "/feature-modules/health-documents";
const FORMS = "/feature-modules/forms-signatures";
const SIGNATURES = "/document-signatures/requests";
const FAMILY_DOCS = "/owner-portal/documents";
const SEARCH_PATHS = [HORSES, OWNERS, RIDERS, TODAY, LESSONS, UPCOMING, HEALTH_DOCS, FORMS, SIGNATURES, FAMILY_DOCS];

// Each read's real shape, empty.
const EMPTY = {
  [HORSES]: [], [OWNERS]: [], [RIDERS]: [], [UPCOMING]: [],
  [TODAY]: { anchor_date: "2026-11-22", groups: { overdue_critical: [], due_now: [], later_today: [] }, counts: {} },
  [LESSONS]: { riders: [], lessons: [], allowances: [] },
  [HEALTH_DOCS]: { module: { key: "health-documents" }, records: [] },
  [FORMS]: { module: { key: "forms-signatures" }, records: [] },
  [SIGNATURES]: { requests: [] },
  [FAMILY_DOCS]: { documents: [] },
};
// One "Valencia" match in every read.
const MATCHING = {
  [HORSES]: [{ id: "h1", name: "Valencia" }],
  [OWNERS]: [{ id: "o1", full_name: "Valencia Owner" }],
  [RIDERS]: [{ id: "r1", full_name: "Valencia Rider" }],
  [TODAY]: { groups: { due_now: [{ id: "t1", title: "Valencia hoof check", category: "farrier", scheduled_at: "2026-11-22T15:00:00Z" }] } },
  [LESSONS]: { riders: [], allowances: [], lessons: [{ id: "l1", trainer_name: "Valencia Trainer", start_time: "2026-11-23T15:00:00Z", horse_name: "Bay" }] },
  [UPCOMING]: [{ id: "u1", title: "Valencia vet visit", scheduled_at: "2026-11-24T15:00:00Z", horse_name: "Bay" }],
  [HEALTH_DOCS]: { records: [{ id: "d1", data: { document_type: "Coggins", horse_name: "Valencia" } }] },
  [FORMS]: { records: [{ id: "f1", data: { form_name: "Valencia boarding agreement", status: "sent" } }] },
  [SIGNATURES]: { requests: [{ id: "s1", display_name: "Valencia release", document_type: "release", status: "sent" }] },
  [FAMILY_DOCS]: { documents: [{ id: "fd1", display_name: "Valencia lease", document_type: "lease", status: "sent" }] },
};

let answers;
const Location = () => { const l = useLocation(); return <output data-testid="location">{l.pathname + l.search}</output>; };
function open(role) {
  useAuth.mockReturnValue({ loading: false, user: {
    id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a", barns: [{ barn_id: "barn-a", name: "Barn A", active: true }],
    onboarding_completed: true, facility_setup_complete: true,
  } });
  return render(<MemoryRouter initialEntries={["/start"]}><AppShell /><Location /></MemoryRouter>);
}
async function search(value) {
  fireEvent.change(screen.getByTestId("global-search"), { target: { value } });
  await act(async () => { jest.advanceTimersByTime(180); });
  await act(async () => {});
}
const searched = () => api.get.mock.calls.map(([path]) => path).filter((path) => SEARCH_PATHS.includes(path)).sort();
const results = () => within(screen.getByTestId("global-search-results")).queryAllByTestId(/^global-search-result-/);

beforeEach(() => {
  jest.useFakeTimers("modern");
  jest.clearAllMocks();
  answers = { ...EMPTY };
  api.get.mockImplementation((path) => {
    if (!(path in answers)) return Promise.resolve({ data: [] });
    const answer = answers[path];
    return answer instanceof Error ? Promise.reject(answer) : Promise.resolve({ data: answer });
  });
});
afterEach(() => { cleanup(); jest.runOnlyPendingTimers(); jest.useRealTimers(); });

// RQ5: each source only where the role can open its page (App.js permits), and only where its read serves the role.
const STAFF_WORK = [TODAY];
const SETS = {
  admin: [HORSES, OWNERS, RIDERS, TODAY, HEALTH_DOCS, FORMS, SIGNATURES],
  barn_owner: [HORSES, OWNERS, RIDERS, TODAY, FORMS, SIGNATURES],       // /documents (care) is not a barn owner's
  barn_manager: [HORSES, OWNERS, TODAY, HEALTH_DOCS, FORMS, SIGNATURES], // /riders is admin and barn owner only
  trainer: [HORSES, ...STAFF_WORK, HEALTH_DOCS, FORMS],                   // /owners and /riders refuse a trainer
  groom: [HORSES, ...STAFF_WORK, HEALTH_DOCS, FORMS],
  working_student: [HORSES, ...STAFF_WORK, HEALTH_DOCS, FORMS],
  horse_owner: [LESSONS, UPCOMING, FAMILY_DOCS],                          // /horses/:id is barn staff only
  parent: [LESSONS, FAMILY_DOCS],
  rider: [LESSONS, FAMILY_DOCS],
  veterinarian: [], farrier: [], service_provider: [], unknown: [],
};

test.each(Object.entries(SETS))("%s searches only the categories whose pages it can open", async (role, expected) => {
  open(role);
  await search("Valencia");
  expect(searched()).toEqual([...expected].sort());
});

test.each([
  ["trainer", "owner"], ["trainer", "rider"], ["barn_manager", "rider"],
  ["rider", "rider"], ["horse_owner", "horse"], ["parent", "horse"], ["veterinarian", "horse"],
])("a %s gets no %s results, even when that read would answer", async (role, label) => {
  answers = { ...MATCHING };
  open(role);
  await search("Valencia");
  expect(screen.queryAllByTestId(`global-search-result-${label}`)).toHaveLength(0);
});

test("a category that doesn't apply is absent, never 'could not be searched'", async () => {
  open("veterinarian");
  await search("Valencia");
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  expect(screen.queryByTestId("global-search-loading")).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-empty")).toHaveTextContent("No matches");
});

test.each([
  ["groom", TODAY, "Work", "Valencia hoof check", "/today"],
  ["trainer", HEALTH_DOCS, "Document", "Coggins", "/documents"],
  ["barn_manager", FORMS, "Document", "Valencia boarding agreement", "/forms-signatures"],
  ["barn_owner", SIGNATURES, "Document", "Valencia release", "/forms-signatures"],
  ["horse_owner", LESSONS, "Lesson", "Lesson with Valencia Trainer", "/my-lessons"],
  ["horse_owner", UPCOMING, "Visit", "Valencia vet visit", "/owner-portal"],
  ["rider", FAMILY_DOCS, "Document", "Valencia lease", "/owner-documents"],
])("a %s finds %s rows by title, with a type, and opens its page", async (role, path, label, title, to) => {
  answers = { ...EMPTY, [path]: MATCHING[path] };
  open(role);
  await search("Valencia");
  const [row] = results();
  expect(row).toHaveTextContent(title);
  expect(row).toHaveTextContent(label);
  fireEvent.click(row);
  expect(screen.getByTestId("location")).toHaveTextContent(to);
});

test("3 per category and 8 in all, so one category never hides the rest", async () => {
  const five = (make) => Array.from({ length: 5 }, (_, n) => make(n));
  answers = {
    ...EMPTY,
    [HORSES]: five((n) => ({ id: `h${n}`, name: `Valencia ${n}` })),
    [OWNERS]: five((n) => ({ id: `o${n}`, full_name: `Valencia Owner ${n}` })),
    [TODAY]: { groups: { due_now: five((n) => ({ id: `t${n}`, title: `Valencia task ${n}` })) } },
    [HEALTH_DOCS]: { records: five((n) => ({ id: `d${n}`, data: { document_type: `Valencia doc ${n}` } })) },
  };
  open("barn_manager");
  await search("Valencia");
  const labels = results().map((row) => row.dataset.testid.replace("global-search-result-", ""));
  expect(labels).toEqual(["horse", "horse", "horse", "owner", "owner", "owner", "work", "work"]);
});

test.each(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent", "rider"])(
  "%s can open Messages from search, with no query, outside the results", async (role) => {
    open(role);
    await search("Valencia");
    const link = screen.getByTestId("global-search-open-messages");
    expect(link).toHaveTextContent("Open Messages");
    expect(screen.queryByText(/Search messages/)).not.toBeInTheDocument();
    expect(results()).not.toContain(link);
    // Enter opens the first result, never Messages.
    fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Enter" });
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/start$/);
    fireEvent.click(link);
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/messaging$/);
  });

test.each(["veterinarian", "farrier", "service_provider", "unknown"])("%s, who cannot open Messages, gets no Messages link", async (role) => {
  open(role);
  await search("Valencia");
  expect(screen.queryByTestId("global-search-open-messages")).not.toBeInTheDocument();
});

test("family documents come from the active barn only, and the withheld count is never shown", async () => {
  answers = {
    ...EMPTY,
    [FAMILY_DOCS]: {
      contexts: true, withheld_barns: 2,
      barns: [{ barn_id: "barn-a", name: "Barn A", active: true }, { barn_id: "barn-b", name: "Barn B", active: false }],
      documents: [
        { id: "a1", barn_id: "barn-a", barn_name: "Barn A", display_name: "Valencia lease" },
        { id: "b1", barn_id: "barn-b", barn_name: "Barn B", display_name: "Valencia waiver" },
        { id: "x1", display_name: "Valencia unknown barn" },
      ],
    },
  };
  open("parent");
  await search("Valencia");
  expect(results().map((row) => row.textContent)).toEqual([expect.stringContaining("Valencia lease")]);
  const panel = screen.getByTestId("global-search-results");
  expect(panel).not.toHaveTextContent(/Barn B|withheld|2 barns|Valencia waiver|unknown barn/);
});

test("with barn contexts off, family documents are the active barn's own read and all show", async () => {
  answers = { ...EMPTY, [FAMILY_DOCS]: { documents: [{ id: "a1", display_name: "Valencia lease" }, { id: "a2", display_name: "Valencia waiver" }] } };
  open("horse_owner");
  await search("Valencia");
  expect(results().map((row) => row.textContent)).toEqual([expect.stringContaining("Valencia lease"), expect.stringContaining("Valencia waiver")]);
});

test.each([
  ["groom", "Could not search horses, work or documents. Try again."],
  ["barn_manager", "Could not search horses, people, work or documents. Try again."],
  ["horse_owner", "Could not search work or documents. Try again."],
])("when every read fails, a %s is told what could not be searched", async (role, copy) => {
  answers = Object.fromEntries(SEARCH_PATHS.map((path) => [path, new Error("down")]));
  open(role);
  await search("Valencia");
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent(copy);
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
});

test("a read that answers in the wrong shape cannot establish there are no matches", async () => {
  answers = { ...EMPTY, [TODAY]: [] };      // a list where the day's groups belong
  open("groom");
  await search("Valencia");
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent("Some records could not be searched");
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
});
