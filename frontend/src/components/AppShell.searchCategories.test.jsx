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
let mockActiveBarn = "barn-a";
let mockCredentialsCurrent = true;
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => mockActiveBarn },
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => mockCredentialsCurrent,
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
const person = (role, extra = {}) => ({
  id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a", barns: [{ barn_id: "barn-a", name: "Barn A", active: true }],
  onboarding_completed: true, facility_setup_complete: true, ...extra,
});
const shell = () => <MemoryRouter initialEntries={["/start"]}><AppShell /><Location /></MemoryRouter>;
function open(role, extra) {
  useAuth.mockReturnValue({ loading: false, user: person(role, extra) });
  return render(shell());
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
  mockActiveBarn = "barn-a";
  mockCredentialsCurrent = true;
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

const five = (make) => Array.from({ length: 5 }, (_, n) => make(n));
const labelsShown = () => results().map((row) => row.dataset.testid.replace("global-search-result-", ""));

test("8 in all, filled a category at a time, so no category with a match is hidden by the others", async () => {
  answers = {
    ...EMPTY,
    [HORSES]: five((n) => ({ id: `h${n}`, name: `Valencia ${n}` })),
    [OWNERS]: five((n) => ({ id: `o${n}`, full_name: `Valencia Owner ${n}` })),
    [TODAY]: { groups: { due_now: five((n) => ({ id: `t${n}`, title: `Valencia task ${n}` })) } },
    [HEALTH_DOCS]: { records: five((n) => ({ id: `d${n}`, data: { document_type: `Valencia doc ${n}` } })) },
  };
  open("barn_manager");
  await search("Valencia");
  expect(labelsShown()).toEqual(["horse", "horse", "owner", "owner", "work", "work", "document", "document"]);
});

test("3 per category at most, across that category's sources, when the others leave room", async () => {
  answers = {
    ...EMPTY,
    [OWNERS]: five((n) => ({ id: `o${n}`, full_name: `Valencia Owner ${n}` })),
    [RIDERS]: five((n) => ({ id: `r${n}`, full_name: `Valencia Rider ${n}` })),
    [HORSES]: five((n) => ({ id: `h${n}`, name: `Valencia ${n}` })),
  };
  open("admin");
  await search("Valencia");
  // People are owners and riders together: 3 in all, never 3 of each.
  expect(labelsShown()).toEqual(["horse", "horse", "horse", "owner", "owner", "owner"]);
});

test("a lesson's time is the barn's, with its zone, as on My Lessons; a date alone shows no time", async () => {
  jest.setSystemTime(new Date("2026-11-22T12:00:00Z"));
  answers = { ...EMPTY, [LESSONS]: { riders: [], allowances: [], barn_timezone: "America/Denver", lessons: [
    { id: "l1", trainer_name: "Valencia Trainer", start_time: "2026-11-23T17:00:00Z", status: "scheduled" },
    { id: "l2", trainer_name: "Valencia Coach", start_time: "2026-11-24", status: "scheduled" },
  ] } };
  open("parent");
  await search("Valencia");
  const [timed, dated] = results();
  expect(timed).toHaveTextContent(/10:00\sAM/);
  expect(timed).toHaveTextContent(/MT|MST|GMT-7/);
  expect(dated).toHaveTextContent("Time to be confirmed");
});

test("a family's coming lessons come first, soonest first, and each says its status as My Lessons does", async () => {
  jest.setSystemTime(new Date("2026-11-22T12:00:00Z"));
  answers = { ...EMPTY, [LESSONS]: { riders: [], allowances: [], barn_timezone: "America/Denver", lessons: [
    { id: "old", trainer_name: "Valencia Trainer", start_time: "2026-03-03T17:00:00Z", status: "completed" },
    { id: "gone", trainer_name: "Valencia Trainer", start_time: "2026-11-30T17:00:00Z", status: "cancelled" },
    { id: "later", trainer_name: "Valencia Trainer", start_time: "2026-12-07T17:00:00Z", status: "scheduled" },
    { id: "next", trainer_name: "Valencia Trainer", start_time: "2026-11-23T17:00:00Z", status: "scheduled" },
  ] } };
  open("parent");
  await search("Valencia");
  const rows = results();
  expect(rows).toHaveLength(3);
  expect(rows[0]).toHaveTextContent(/Nov 23/);
  expect(rows[0]).toHaveTextContent("scheduled");
  expect(rows[1]).toHaveTextContent(/Dec 7/);
  expect(rows[2]).not.toHaveTextContent(/Mar 3/);   // the newest of the rest, not the oldest
  expect(rows[2]).toHaveTextContent("cancelled");
});

test("a group lesson names its trainer as My Lessons does, and the full name is never matched", async () => {
  answers = { ...EMPTY, [LESSONS]: { riders: [], allowances: [], lessons: [
    { id: "g1", group: true, trainer_name: "Valencia Doehring", start_time: "2026-11-23T17:00:00Z", status: "scheduled" },
  ] } };
  open("rider");
  await search("Valencia");
  expect(results()[0]).toHaveTextContent("Group lesson with Valencia D.");
  expect(results()[0]).not.toHaveTextContent("Doehring");
  await search("Doehring");
  expect(results()).toHaveLength(0);
});

test("work and visit rows show their kind and horse, never a time from this browser's clock", async () => {
  answers = { ...MATCHING };
  open("horse_owner");
  await search("Valencia");
  const visit = screen.getByTestId("global-search-result-visit");
  expect(visit.querySelector(".text-sm.truncate")).toHaveTextContent(/^Bay$/);
  cleanup();
  open("groom");
  await search("Valencia");
  expect(screen.getByTestId("global-search-result-work").querySelector(".text-sm.truncate")).toHaveTextContent(/^farrier$/);
});

test("8 can be reached in the middle of a round: three full categories give 3, 3 and 2", async () => {
  answers = {
    ...EMPTY,
    [HORSES]: five((n) => ({ id: `h${n}`, name: `Valencia ${n}` })),
    [OWNERS]: five((n) => ({ id: `o${n}`, full_name: `Valencia Owner ${n}` })),
    [TODAY]: { groups: { due_now: five((n) => ({ id: `t${n}`, title: `Valencia task ${n}` })) } },
  };
  open("admin");
  await search("Valencia");
  expect(labelsShown()).toEqual(["horse", "horse", "horse", "owner", "owner", "owner", "work", "work"]);
});

test.each([[[[]]], [["Valencia"]]])("a horse list with a row %p that is not a record is malformed", async (rows) => {
  answers = { ...EMPTY, [HORSES]: rows };
  open("trainer");
  await search("Valencia");
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent("Some records could not be searched");
});

test("once an owner has paid, search reads again as that owner", async () => {
  answers = { ...MATCHING };
  const view = open("horse_owner", { payment_required: true });
  await search("Valencia");
  expect(searched()).toEqual([]);
  useAuth.mockReturnValue({ loading: false, user: person("horse_owner") });
  view.rerender(shell());
  await act(async () => { jest.advanceTimersByTime(180); });
  await act(async () => {});
  expect(searched()).toEqual([FAMILY_DOCS, LESSONS, UPCOMING].sort());
  expect(screen.getAllByTestId("global-search-result-lesson")).toHaveLength(1);
});

test("Messages keeps the query for this history entry, and not at all if the barn changed unannounced", async () => {
  const searchReturn = require("../lib/searchReturn");
  const kept = jest.spyOn(searchReturn, "keepSearchForReturn");
  open("groom");
  await search("Valencia");
  fireEvent.click(screen.getByTestId("global-search-open-messages"));
  expect(kept).toHaveBeenCalledWith(expect.objectContaining({ query: "Valencia", entryKey: expect.any(String) }));
  cleanup(); kept.mockClear();
  open("groom");
  await search("Valencia");
  mockActiveBarn = "barn-b";     // the barn changed with no signal
  fireEvent.click(screen.getByTestId("global-search-open-messages"));
  expect(kept).not.toHaveBeenCalled();
  expect(screen.getByTestId("location")).toHaveTextContent(/^\/messaging$/);
  kept.mockRestore();
});

test("a query typed under one barn is never kept under another, even after the shell renders the new barn", async () => {
  // CodeRabbit on #1679: once the shell re-renders, its authority is the new barn's, but the query was typed earlier.
  const searchReturn = require("../lib/searchReturn");
  const kept = jest.spyOn(searchReturn, "keepSearchForReturn");
  const view = open("groom");
  await search("Valencia");
  mockActiveBarn = "barn-b";
  view.rerender(shell());
  await act(async () => {});
  fireEvent.click(screen.getByTestId("global-search-open-messages"));
  expect(kept).not.toHaveBeenCalled();
  kept.mockRestore();
});

test("an owner who must pay first searches pages only, with no Messages link and nothing that failed", async () => {
  answers = Object.fromEntries(SEARCH_PATHS.map((path) => [path, Object.assign(new Error("402"), { response: { status: 402 } })]));
  open("horse_owner", { payment_required: true });
  await search("Valencia");
  expect(searched()).toEqual([]);
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  expect(screen.queryByTestId("global-search-open-messages")).not.toBeInTheDocument();
});

test.each([
  ["a groom's day with groups as a list", "groom", TODAY, { groups: [] }],
  ["a groom's day with one group not a list", "groom", TODAY, { groups: { due_now: {} } }],
  ["a family's documents as a bare list", "rider", FAMILY_DOCS, []],
  ["a horse list holding a row that is not a record", "trainer", HORSES, [null]],
])("%s cannot establish there are no matches", async (_name, role, path, answer) => {
  answers = { ...EMPTY, [path]: answer };
  open(role);
  await search("Valencia");
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent("Some records could not be searched");
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
});

test("a role with no record category, in a session not yet confirmed, is never told something could not be searched", async () => {
  mockCredentialsCurrent = false;
  open("veterinarian");
  await search("Valencia");
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
});

test("a role change mid-search drops the old role's answers and searches as the new role", async () => {
  let late;
  answers = { ...MATCHING };
  api.get.mockImplementation((path) => (path === HORSES ? new Promise((resolve) => { late = resolve; })
    : Promise.resolve({ data: path in answers ? answers[path] : [] })));
  const view = open("groom");
  await search("Valencia");
  useAuth.mockReturnValue({ loading: false, user: person("parent") });
  view.rerender(shell());
  await act(async () => { jest.advanceTimersByTime(180); });
  await act(async () => { late({ data: MATCHING[HORSES] }); });
  expect(screen.queryAllByTestId("global-search-result-horse")).toHaveLength(0);
  expect(screen.getAllByTestId("global-search-result-lesson")).toHaveLength(1);
});

test("with barn contexts on and no confirmed active barn, no family document is shown", async () => {
  mockActiveBarn = null;
  answers = { ...EMPTY, [FAMILY_DOCS]: { contexts: true, documents: [{ id: "a1", barn_id: "barn-a", display_name: "Valencia lease" }] } };
  open("parent", { barn_id: null, barns: [] });
  await search("Valencia");
  expect(screen.queryAllByTestId("global-search-result-document")).toHaveLength(0);
});

test.each(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent", "rider"])(
  "%s can open Messages from search, with no query, outside the results", async (role) => {
    answers = { ...MATCHING };
    open(role);
    await search("Valencia");
    const link = screen.getByTestId("global-search-open-messages");
    expect(link).toHaveTextContent("Open Messages");
    expect(screen.queryByText(/Search messages/)).not.toBeInTheDocument();
    // A real button, reached with the keyboard, and never one of the results.
    expect(link.tagName).toBe("BUTTON");
    expect(link).not.toHaveAttribute("tabindex", "-1");
    expect(screen.getByRole("listbox")).not.toContainElement(link);
    fireEvent.click(link);
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/messaging$/);
  });

test.each(["groom", "parent"])("for a %s, Enter opens the first result, never Messages", async (role) => {
  answers = { ...MATCHING };
  open(role);
  await search("Valencia");
  fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Enter" });
  expect(screen.getByTestId("location")).not.toHaveTextContent("/messaging");
  expect(screen.getByTestId("location")).not.toHaveTextContent(/^\/start$/);
});

test("opening Messages keeps the query for the return, as opening a result does", async () => {
  const searchReturn = require("../lib/searchReturn");
  const kept = jest.spyOn(searchReturn, "keepSearchForReturn");
  open("groom");
  await search("Valencia");
  fireEvent.click(screen.getByTestId("global-search-open-messages"));
  expect(kept).toHaveBeenCalledWith(expect.objectContaining({ query: "Valencia" }));
  kept.mockRestore();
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

test("with barn contexts off, a row from another barn never reaches search", async () => {
  // Lead, 23:25Z: "switch off, a row from another barn never reaches search". The server reads only the active barn
  // (test_owner_document_contexts: off reads the active barn only); search refuses a row naming another all the same.
  answers = { ...EMPTY, [FAMILY_DOCS]: { documents: [
    { id: "a1", display_name: "Valencia lease" },
    { id: "b1", barn_id: "barn-b", display_name: "Valencia waiver" },
  ] } };
  open("parent");
  await search("Valencia");
  expect(results().map((row) => row.textContent)).toEqual([expect.stringContaining("Valencia lease")]);
  expect(screen.getByTestId("global-search-results")).not.toHaveTextContent("Valencia waiver");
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
