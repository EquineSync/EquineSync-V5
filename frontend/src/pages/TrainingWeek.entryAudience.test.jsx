import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import Sidebar from "../components/Sidebar";
import RiderDashboard from "../features/dashboards/RiderDashboard";
import { api } from "../lib/api";
import { resetRiderOwnsHorse } from "../lib/riderHorsesCapability";
import GrantedLedgerView from "./GrantedLedgerView";
import HorseProfile from "./HorseProfile";
import Horses from "./Horses";
import OwnerCareLedger from "./OwnerCareLedger";
import OwnerHorses from "./OwnerHorses";
import OwnerPortal from "./OwnerPortal";

let mockUser;
const mockBarn = "selected-barn";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => mockBarn },
}));
jest.mock("../components/ProfileMenu", () => () => <button type="button">Profile</button>);

beforeAll(() => {
  Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
});

const horse = { id: "h1", name: "Juniper", barn_id: mockBarn, status: "active" };
const weekPath = "/horses/h1/training-week";
const summaryPath = "/horse-ledger/h1/owner-summary";
const fullLedger = "/owner/horses/h1";
const monday = "2026-11-23";
const nextMonday = "2026-11-30";
const staffActions = /view work record|record exception|edit linked goals|correct record/i;
const priorLog = "Shared care-summary training";
const weekLog = "Shared week lesson";
const refuseDetail = "Private refusal detail";
const openWork = {
  kind: "program_work", id: "work-1", slot: 1, planned: "ride", state: "open", counts_toward_review: true,
};
const lesson = {
  kind: "lesson", id: "lesson-1", start_time: "2026-11-25T16:00:00Z", duration_min: 30,
  trainer_name: weekLog, actual_recorded: true, counts_toward_review: true,
  // Deliberately over-returned staff DTO field. The read-only UI must ignore it.
  attendance: "attended",
};
const lessonDay = {
  date: "2026-11-25", sessions: [openWork, lesson],
  review: "More than one session is recorded for this day; a person should check it.",
};
const emptyDay = date => ({ date, sessions: [], review: null });
const ownerWeek = {
  horse: { id: horse.id, name: horse.name }, week_of: monday, barn_timezone: "America/Chicago",
  days: [emptyDay(monday), emptyDay("2026-11-24"), lessonDay, ...[26, 27, 28, 29].map(day => emptyDay(`2026-11-${day}`))],
  truncated: false, limits: ["Only recorded sessions appear."],
};
const partialWeek = { ...ownerWeek, days: [lessonDay, emptyDay("2026-11-26")] };
const summary = {
  horse_id: horse.id, care_status: "all_clear", summary_cards: [], recent_owner_requests: [],
  visible_sections: { identity: { name: horse.name } },
  training_summary: { recent_training: [{ id: "care-log", discipline: priorLog, date: monday }] },
};
const share = {
  horse_id: horse.id, preview: false, identity: { name: horse.name },
  material_records_notice: "Shared care record", redactions_applied: [], sections: {},
};
const ok = data => Promise.resolve({ data });
const refused = () => Promise.reject({ response: { status: 404, data: { detail: refuseDetail } } });
const weekCalls = () => api.get.mock.calls.filter(([path]) => path === weekPath);
const requestScope = () => ({ _expectedBarn: mockBarn, _expectedUser: mockUser.id });

function serve(role, { isOwner = true, readWeek = config => config?.params?.week_of === nextMonday ?
  refused() : ok(ownerWeek) } = {}) {
  mockUser = { id: "reader", role, full_name: "Week Reader", barn_id: "home-barn", workspace: "barn" };
  api.get.mockImplementation((path, config) => {
    if (path === "/owner/horses") return ok({ items: [{ ...horse, ...(isOwner && { owned: true }) }] });
    if (path === "/owner-portal/horses") return ok({ items: [{ ...horse, guarded: true, ...(isOwner && { owned: true }) }] });
    if (path === summaryPath) return ok(summary);
    if (path === "/horses/h1/ledger-view") return ok(share);
    if (path === "/horses") return ok([horse]);
    if (path === "/horses/h1") return ok(horse);
    if (path === weekPath) return readWeek(config);
    if (path === "/service-requests" || path.startsWith("/horse-ledger/h1/owner-service-requests")) return ok({ items: [] });
    if (/^\/(medications|vet-records|injuries|wellness|training)\?/.test(path)) return ok([]);
    return refused();
  });
}

async function mount(path) {
  await act(async () => {
    render(<MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/dashboard/rider" element={<><Sidebar /><RiderDashboard /></>} />
        <Route path="/my-horses" element={<OwnerHorses />} />
        <Route path="/owner-portal" element={<OwnerPortal />} />
        <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
        <Route path="/my-horses/training/:horseId" element={<OwnerCareLedger purpose="training" />} />
        <Route path="/horses" element={<Horses />} />
        <Route path="/horses/:id" element={<HorseProfile />} />
        <Route path="/horses/:horseId/ledger-view" element={<GrantedLedgerView />} />
      </Routes>
    </MemoryRouter>);
  });
}

const click = async element => { await act(async () => { fireEvent.click(element); }); };

function draftOpen(adapter, subjectId) {
  return ["/recovery-drafts/open", {
    adapter, subject_id: subjectId, record_id: null, source_version: "everyday-editor:v1",
  }, requestScope()];
}

async function openProfileTraining() {
  await mount("/horses");
  await click(await screen.findByTestId("horse-card-h1"));
  const tab = await screen.findByTestId("tab-training");
  // Only the Overview tab's existing stall-rest draft opens may precede Training.
  expect(api.post.mock.calls).toHaveLength(2);
  expect(api.post.mock.calls).toEqual(expect.arrayContaining([
    draftOpen("care_editor_stall_start", horse.id),
    draftOpen("care_editor_stall_end", horse.id),
  ]));
  const priorPostCount = api.post.mock.calls.length;
  await click(tab);
  expect(screen.queryByTestId("horse-profile-page")).toBeVisible();
  return priorPostCount;
}

function expectNoWorkAuthority(priorPostCount = 0) {
  expect(screen.queryByRole("button", { name: staffActions })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Work record" })).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path).filter(path =>
    path === "/training/loggable-horses" || path.startsWith("/training-work/"))).toEqual([]);
  expect(api.post.mock.calls.slice(priorPostCount)).toEqual([]);
  for (const method of [api.put, api.patch, api.delete]) expect(method).not.toHaveBeenCalled();
}

function expectInitialWeekRequest() {
  expect(weekCalls()).toEqual([[weekPath, expect.objectContaining(requestScope())]]);
  expect(weekCalls()[0][1].params ?? {}).not.toHaveProperty("week_of");
}

function expectReadOnlyWeek(priorPostCount) {
  expect(screen.queryByRole("heading", { name: "Training week" })).toBeVisible();
  expect(screen.queryByText(`Week of ${monday} · America/Chicago`)).toBeVisible();
  for (const { date } of ownerWeek.days) expect(screen.queryByRole("heading", { name: date })).toBeVisible();
  expect(screen.queryByText(/Planned ride · slot 1/)).toBeVisible();
  expect(screen.queryByText(new RegExp(weekLog))).toBeVisible();
  expect(screen.queryByText(/\battended\b/i)).not.toBeInTheDocument();
  expectNoWorkAuthority(priorPostCount);
}

function expectNoWeek(priorPostCount) {
  expect(screen.queryByRole("heading", { name: "Training week" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /previous week|next week|return to week/i })).not.toBeInTheDocument();
  expect(screen.queryByText(new RegExp(`${weekLog}|${refuseDetail}|No sessions to show`))).not.toBeInTheDocument();
  expectNoWorkAuthority(priorPostCount);
}

beforeEach(() => {
  jest.resetAllMocks();
  resetRiderOwnsHorse();
  window.localStorage.clear();
});

test("R002 rider co-owner opens the authoritative read-only week from the actual dashboard menu", async () => {
  serve("rider");
  await mount("/dashboard/rider");
  await click(await screen.findByRole("link", { name: "My Horses" }));
  await click(await screen.findByRole("link", { name: horse.name }));
  expect(screen.queryByTestId("owner-care-ledger")).toBeVisible();
  expectInitialWeekRequest();
  expectReadOnlyWeek();
});

test.each([
  ["independent co-owner", true],
  ["guardian only", false],
])("R002 parent as %s gets a separate week decision on the same full ledger", async (_standing, isOwner) => {
  serve("parent", { isOwner, readWeek: isOwner ? () => ok(ownerWeek) : refused });
  await mount("/owner-portal");
  const ledgerLink = await screen.findByRole("link", { name: "Documents and details for Juniper" });
  expect(api.post.mock.calls).toEqual([draftOpen("service_request_editor", mockBarn)]);
  const priorPostCount = api.post.mock.calls.length;
  await click(ledgerLink);
  expect(screen.queryByTestId("owner-care-ledger")).toBeVisible();
  expect(screen.queryByText(new RegExp(priorLog))).toBeVisible();
  expectInitialWeekRequest();
  if (isOwner) expectReadOnlyWeek(priorPostCount);
  else {
    expect(screen.queryByText("This view is unavailable.")).not.toBeInTheDocument();
    expectNoWeek(priorPostCount);
  }
});

test.each([
  ["direct owner", true],
  ["role only", false],
])("R002 barn owner as %s gets only the server's decision on Horses > Training", async (_standing, isOwner) => {
  serve("barn_owner", { readWeek: isOwner ? () => ok(ownerWeek) : refused });
  const priorPostCount = await openProfileTraining();
  expectInitialWeekRequest();
  if (isOwner) expectReadOnlyWeek(priorPostCount);
  else {
    // A refused first read leaves the Training tab without a week card, as on the owner ledger.
    expect(screen.queryByText("This view is unavailable.")).not.toBeInTheDocument();
    expectNoWeek(priorPostCount);
  }
});

test.each(["admin", "barn_manager"])("R002 %s owner-ledger preview keeps the summary and makes no week request", async role => {
  serve(role);
  await mount(fullLedger);
  expect(screen.queryByTestId("owner-care-back")).toHaveAttribute("href", "/horses");
  expect(screen.queryByText(new RegExp(priorLog))).toBeVisible();
  expect(weekCalls()).toEqual([]);
  expectNoWeek();
});

test("R002 Training Notes keeps its summary without starting full-ledger week discovery", async () => {
  serve("horse_owner");
  await mount("/my-horses/training/h1");
  expect(within(screen.getByTestId("owner-purpose-training")).queryByText(new RegExp(priorLog))).toBeVisible();
  expect(weekCalls()).toEqual([]);
  expectNoWeek();
});

test("R002 a successful shared-ledger grant starts neither the full ledger nor the week read", async () => {
  serve("parent", { isOwner: false });
  await mount("/horses/h1/ledger-view?grant_id=g1");
  expect(screen.queryByTestId("ledger-view-page")).toBeVisible();
  expect(screen.queryByText("Shared care record")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/ledger-view", { params: { grant_id: "g1" } });
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain(summaryPath);
  expect(weekCalls()).toEqual([]);
  expectNoWeek();
});

test("R002 an adjacent owner refusal permits a fresh return to the last week", async () => {
  serve("horse_owner");
  await mount(fullLedger);
  expectReadOnlyWeek();
  await click(screen.getByRole("button", { name: "Next week" }));
  expect(screen.queryByText("This view is unavailable.")).toBeVisible();
  expect(screen.queryByText(new RegExp(`${weekLog}|${refuseDetail}`))).not.toBeInTheDocument();
  const back = screen.queryByRole("button", { name: /return to week of 2026-11-23/i });
  expect(back).toBeVisible();
  await click(back);
  expectReadOnlyWeek();
  expect(weekCalls().map(([, config]) => config.params?.week_of)).toEqual([undefined, nextMonday, monday]);
});

test("R002 initial owner refusal keeps the successful care summary and hides week content", async () => {
  serve("horse_owner", { readWeek: refused });
  await mount(fullLedger);
  expect(screen.queryByText(new RegExp(priorLog))).toBeVisible();
  expectInitialWeekRequest();
  expect(screen.queryByText("This view is unavailable.")).not.toBeInTheDocument();
  expectNoWeek();
});

test("R002 an authorized partial projection distinguishes its empty date from withheld dates", async () => {
  const allowed = [{ ...lessonDay, sessions: [lesson], review: null }, emptyDay("2026-11-26")];
  serve("trainer", { readWeek: () => ok({ ...ownerWeek, days: allowed }) });
  const priorPostCount = await openProfileTraining();
  expectInitialWeekRequest();
  expect(screen.queryByText(new RegExp(weekLog))).toBeVisible();
  expect(screen.queryByText("Only the dates available to you are shown.")).toBeVisible();
  expect(screen.queryByRole("heading", { name: monday })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "2026-11-26" })).toBeVisible();
  expect(screen.queryAllByText("No sessions to show for this day.")).toHaveLength(1);
  expectNoWorkAuthority(priorPostCount);
});

test("R002 a co-owning assigned trainer sees neutral copy for an empty authorized day", async () => {
  const sharedLesson = {
    kind: "lesson", id: lesson.id, start_time: lesson.start_time, duration_min: lesson.duration_min,
    trainer_name: lesson.trainer_name, actual_recorded: true, counts_toward_review: true,
  };
  const assignedDay = { ...lessonDay, review: null, sessions: [
    sharedLesson, { kind: "other_trainer_session", counts_toward_review: false },
  ] };
  // As in the backend dual-reader fixture, Monday is owner-readable but its
  // private lesson falls before the trainer's assignment and is omitted.
  serve("trainer", { readWeek: () => ok({ ...ownerWeek,
    days: ownerWeek.days.map(day => day.date === assignedDay.date ? assignedDay : day),
  }) });
  const priorPostCount = await openProfileTraining();
  expectInitialWeekRequest();
  const mondaySection = within(screen.getByRole("heading", { name: monday }).closest("section"));
  expect(mondaySection.queryByText(/lesson|trainer|attended|no show/i)).not.toBeInTheDocument();
  expect(screen.queryByText(`Lesson · Actual horse recorded · ${weekLog}`)).toBeVisible();
  expect(screen.queryByText("Another trainer’s session")).toBeVisible();
  expect(screen.queryByText(/\battended\b|no show/i)).not.toBeInTheDocument();
  expectNoWorkAuthority(priorPostCount);
  expect(mondaySection.queryByText("No sessions to show for this day.")).toBeVisible();
  expect(mondaySection.queryByText("No sessions recorded.")).not.toBeInTheDocument();
});

test.each([
  ["wrong horse", { horse: { id: "other" } }],
  ["non-Monday anchor", { week_of: "2026-11-24" }],
  ["out-of-week date", { days: [lessonDay, emptyDay(nextMonday)] }],
  ["duplicate date", { days: [lessonDay, { ...lessonDay, sessions: [] }] }],
  ["unsorted dates", { days: [emptyDay("2026-11-26"), lessonDay] }],
  ["empty dates", { days: [] }],
])("R002 rejects a malformed week with %s before rendering any week content", async (_fault, override) => {
  serve("horse_owner", { readWeek: () => ok({ ...partialWeek, ...override }) });
  await mount(fullLedger);
  expect(screen.queryByText(new RegExp(priorLog))).toBeVisible();
  expectInitialWeekRequest();
  expect(screen.queryByText(/Could not load the training week/)).toBeVisible();
  expectNoWeek();
});
