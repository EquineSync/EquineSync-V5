// FF-19-R005: the booking form can say which lesson a block is for. The board's lesson link had no way in on a screen.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const mockUser = { id: "m1", role: "barn_manager" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockRecovery = { busy: false, capture: () => () => true, requestConfig: {}, refreshSource: async () => {} };  // stable: the page's effects depend on these
jest.mock("../hooks/useOperationalRecovery", () => ({ __esModule: true, default: () => mockRecovery }));
const mockExecute = jest.fn();
const mockEditor = { busy: false, disabled: false, refreshSource: async () => {}, execute: (...args) => mockExecute(...args) };
let mockEditorOptions = null;
jest.mock("../hooks/useWorkspaceEditor", () => ({ __esModule: true, default: (options) => { mockEditorOptions = options; return mockEditor; } }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/CareEditorStatus", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/ArenaResourcesCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: ({ open, fields, transform }) => (open
  ? <ul data-testid="sheet" data-saved={JSON.stringify(transform({ status: "open", lesson_id: "l1" }))}>{fields.map((f) => <li key={f.key} data-testid={`field-${f.key}`}>{(f.opts || []).map((o) => o.l || o).join("|")}</li>)}</ul> : null) }));
import { api } from "../lib/api";
import { toast } from "sonner";
import ArenaSchedule, { blockData, lessonOptions } from "./ArenaSchedule";

const NOW = new Date("2026-11-04T12:00:00Z");
const lesson = (id, start_time, extra) => ({ id, start_time, ...extra });

const serve = ({ links = true, lessons = [lesson("l1", "2099-01-02T10:00:00Z", { rider_name: "Riley", horse_name: "Ace" })], blocks = [], shared = [] } = {}) =>
  api.get.mockImplementation((url) => {
    if (url === "/lessons") return lessons ? Promise.resolve({ data: lessons }) : Promise.reject(new Error("offline"));
    if (url === "/arena-schedule-share") return Promise.resolve({ data: { share: {}, blocks: shared, ...(links ? { lesson_links: true } : {}) } });
    return Promise.resolve({ data: { records: blocks } });
  });
const openSheet = async () => {
  fireEvent.click((await screen.findAllByRole("button", { name: /Add (first )?block/ }))[0]);
  await screen.findByTestId("sheet");
};

const BLOCK = { id: "b1", data: { arena_name: "Indoor", title: "Lesson block", date: "2099-01-02", status: "open" } };

beforeEach(() => { jest.resetAllMocks(); mockUser.role = "barn_manager"; });

test("the unpublished sharing metric lets its readable value and warning badge reflow", async () => {
  serve();
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);

  const badge = await screen.findByText("not published");
  const value = screen.getByText("Not published");

  expect(badge).toHaveAttribute("data-tone", "warning");
  expect(badge.parentElement).toContainElement(value);
  expect(badge.parentElement).toHaveClass("flex-wrap");
  expect(value).toHaveClass("min-w-0", "break-words");
});

test("only lessons still to come are offered, soonest first, never a cancelled one", () => {
  const rows = [lesson("later", "2026-11-06T10:00:00Z"), lesson("soon", "2026-11-05T10:00:00Z", { rider_name: "Riley" }),
    lesson("past", "2026-11-03T10:00:00Z"), lesson("off", "2026-11-05T11:00:00Z", { status: "Cancelled" }),
    lesson("off2", "2026-11-05T12:00:00Z", { cancelled: true })];
  const options = lessonOptions(rows, NOW);
  expect(options.map((o) => o.v)).toEqual(["soon", "later"]);
  expect(options[0].l).toContain("Riley");
  expect(lessonOptions(undefined, NOW)).toEqual([]);
});

test("a lesson on a block left open makes it a lesson block; any other status is the manager's", () => {
  expect(blockData({ status: "open", lesson_id: "l1" }).status).toBe("lesson");
  expect(blockData({ status: "reserved", lesson_id: "l1" }).status).toBe("reserved");
  expect(blockData({ status: "open" }).status).toBe("open");
});

test("the form offers a lesson when the board links lessons", async () => {
  serve();
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await openSheet();
  expect(await screen.findByTestId("field-lesson_id")).toHaveTextContent("Riley · Ace");
  expect(JSON.parse(screen.getByTestId("sheet").dataset.saved)).toEqual({ data: { status: "lesson", lesson_id: "l1" } });
});

test("with lesson links off, no lessons are read and there's no field", async () => {
  serve({ links: false });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await openSheet();
  expect(api.get).not.toHaveBeenCalledWith("/lessons", expect.anything());
  expect(screen.queryByTestId("field-lesson_id")).not.toBeInTheDocument();
});

test("if lessons can't be read, a block can still be added without one", async () => {
  serve({ lessons: null });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await openSheet();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/lessons", expect.anything()));
  expect(screen.getByTestId("field-arena_name")).toBeInTheDocument();
  expect(screen.queryByTestId("field-lesson_id")).not.toBeInTheDocument();
});

test("a lesson can be linked to a block already on the board, and an open block becomes a lesson block", async () => {
  serve({ blocks: [BLOCK] });
  mockExecute.mockResolvedValue({ ok: true });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("arena-row-link-lesson-b1"));
  const pick = await screen.findByTestId("arena-row-lesson-pick-b1");
  await screen.findByRole("option", { name: /Riley · Ace/ });
  expect(screen.getByTestId("arena-row-lesson-save-b1")).toBeDisabled();
  fireEvent.change(pick, { target: { value: "l1" } });
  fireEvent.click(screen.getByTestId("arena-row-lesson-save-b1"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { target_id: "b1", data: { lesson_id: "l1", status: "lesson" } }));
});

test("a linked lesson can be cleared, keeping the block's status", async () => {
  serve({ blocks: [{ id: "b1", data: { ...BLOCK.data, status: "reserved", lesson_id: "l9" } }] });
  mockExecute.mockResolvedValue({ ok: true });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("arena-row-link-lesson-b1"));
  const pick = await screen.findByTestId("arena-row-lesson-pick-b1");
  expect(pick).toHaveValue("l9");                                   // already past, so not in the list: still shown as current
  fireEvent.change(pick, { target: { value: "" } });
  fireEvent.click(screen.getByTestId("arena-row-lesson-save-b1"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { target_id: "b1", data: { lesson_id: "", status: "reserved" } }));
});

test("a refused lesson claims nothing and leaves the choice open; the editor shows the reason", async () => {
  serve({ blocks: [BLOCK] });
  mockExecute.mockResolvedValue(null);
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("arena-row-link-lesson-b1"));
  await screen.findByRole("option", { name: /Riley · Ace/ });
  fireEvent.change(screen.getByTestId("arena-row-lesson-pick-b1"), { target: { value: "l1" } });
  fireEvent.click(screen.getByTestId("arena-row-lesson-save-b1"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByTestId("arena-row-lesson-pick-b1")).toBeInTheDocument();
});

test("while an earlier action is held, Save stays off, so nothing can claim a lesson it didn't save", async () => {
  serve({ blocks: [BLOCK] });
  mockEditor.disabled = true;
  try {
    render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
    fireEvent.click(await screen.findByTestId("arena-row-link-lesson-b1"));
    await screen.findByRole("option", { name: /Riley · Ace/ });
    fireEvent.change(screen.getByTestId("arena-row-lesson-pick-b1"), { target: { value: "l1" } });
    expect(screen.getByTestId("arena-row-lesson-save-b1")).toBeDisabled();
  } finally { mockEditor.disabled = false; }
});

test("a block with no status is sent none", async () => {
  serve({ blocks: [{ id: "b1", data: { arena_name: "Indoor", title: "Lesson block", date: "2099-01-02", lesson_id: "l9" } }] });
  mockExecute.mockResolvedValue({ ok: true });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("arena-row-link-lesson-b1"));
  fireEvent.change(await screen.findByTestId("arena-row-lesson-pick-b1"), { target: { value: "" } });
  fireEvent.click(screen.getByTestId("arena-row-lesson-save-b1"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", { target_id: "b1", data: { lesson_id: "" } }));
});

test("with lesson links off, a block has no lesson control", async () => {
  serve({ links: false, blocks: [BLOCK] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByText("Lesson block");
  expect(screen.queryByTestId("arena-row-link-lesson-b1")).not.toBeInTheDocument();
});

test("while an action is held, the row's status and archive buttons are off and send nothing", async () => {
  serve({ blocks: [BLOCK] });
  mockEditor.disabled = true;
  try {
    render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
    const archive = await screen.findByRole("button", { name: "Archive" });
    const reserved = screen.getByRole("button", { name: "Reserve" });
    [archive, reserved, screen.getByRole("button", { name: "Maintenance" }), screen.getByRole("button", { name: /Lesson/ })]
      .forEach((button) => expect(button).toBeDisabled());
    fireEvent.click(archive);
    fireEvent.click(reserved);
    expect(mockExecute).not.toHaveBeenCalled();
  } finally { mockEditor.disabled = false; }
});

test.each([["Reserve", "update"], ["Archive", "archive"]])("%s refused never reports success", async (name, verb) => {
  serve({ blocks: [BLOCK] });
  mockExecute.mockResolvedValue(null);
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name }));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith(verb, expect.anything()));
  await new Promise((r) => setTimeout(r, 0));
  expect(toast.success).not.toHaveBeenCalled();
});

test.each([["trainer", true], ["horse_owner", false]])("a %s reading the board: lesson link %s, and no row actions", async (role, sees) => {
  mockUser.role = role;
  serve({ shared: [{ id: "b1", ...BLOCK.data, lesson_id: "l1" }] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByText("Lesson block");
  expect(screen.queryAllByTestId("arena-row-lesson-b1")).toHaveLength(sees ? 1 : 0);
  expect(screen.queryByTestId("arena-row-link-lesson-b1")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Archive" })).not.toBeInTheDocument();
});

test("a refused row action's reason reaches the person, wherever the row is on the page", async () => {
  serve({ blocks: [BLOCK] });
  mockEditor.error = "This overlaps another booking.";
  try {
    render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
    await screen.findByRole("button", { name: "Archive" });
    expect(toast.error).toHaveBeenCalledWith("This overlaps another booking.");
    expect(toast.error).toHaveBeenCalledTimes(1);
  } finally { delete mockEditor.error; }
});

test("a released row action reloads the board, so the version is read again before the rows", async () => {
  serve({ blocks: [BLOCK] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByRole("button", { name: "Archive" });
  const order = [];
  const refresh = mockEditor.refreshSource;
  mockEditor.refreshSource = async () => { order.push("version"); };
  const rows = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...rest) => { if (url === "/feature-modules/arena-schedule") order.push("rows"); return rows(url, ...rest); });
  try {
    await act(async () => { await mockEditorOptions.onRejected(); });
    expect(order).toEqual(["version", "rows"]);
  } finally { mockEditor.refreshSource = refresh; }
});

const rowsReads = () => api.get.mock.calls.filter(([url]) => url === "/feature-modules/arena-schedule").length;

test("accepting reviewed values reloads the board, so the rows match the version", async () => {
  serve({ blocks: [BLOCK] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByRole("button", { name: "Archive" });
  const before = rowsReads();
  await act(async () => { await mockEditorOptions.onReviewAccepted(); });
  expect(rowsReads()).toBe(before + 1);
});

test("a restored draft with nothing held reloads the board; one still holding an action does not", async () => {
  serve({ blocks: [BLOCK] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByRole("button", { name: "Archive" });
  const before = rowsReads();
  await act(async () => { mockEditorOptions.onRestore({ baseVersion: "old", pendingCreate: { request_id: "held-1", action: "update", state: "pending" } }); });
  expect(rowsReads()).toBe(before);
  await act(async () => { await mockEditorOptions.onRestore({ baseVersion: "old", pendingCreate: null }); });
  expect(rowsReads()).toBe(before + 1);
});

test("an older load answering last never replaces the newer rows", async () => {
  serve({ blocks: [BLOCK] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByText("Lesson block");
  const late = [];
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...rest) => (url === "/feature-modules/arena-schedule"
    ? new Promise((resolve) => late.push(resolve)) : base(url, ...rest)));
  let first;
  await act(async () => { first = mockEditorOptions.onRejected(); });
  let second;
  await act(async () => { second = mockEditorOptions.onRejected(); });
  await waitFor(() => expect(late).toHaveLength(2));
  const row = (title) => ({ data: { records: [{ id: "b1", data: { ...BLOCK.data, title } }] } });
  await act(async () => { late[1](row("Newer title")); await second; });
  await act(async () => { late[0](row("Older title")); await first; });
  expect(screen.getByText("Newer title")).toBeInTheDocument();
  expect(screen.queryByText("Older title")).not.toBeInTheDocument();
});


test("bookings read, then a refresh that fails: the rows and their actions are gone, the reason is in words, and they return on the next read", async () => {
  serve({ blocks: [BLOCK] });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  expect(await screen.findByRole("button", { name: "Archive" })).toBeEnabled();
  // The editor's version may already be read again; the rows are not, so nothing is offered against them.
  api.get.mockImplementation((url) => {
    if (url === "/feature-modules/arena-schedule") {
      return Promise.reject({ response: { status: 503, data: { detail: { code: "unavailable", message: "Bookings are briefly unavailable." } } } });
    }
    if (url === "/arena-schedule-share") return Promise.resolve({ data: { share: {}, blocks: [] } });
    return Promise.resolve({ data: [] });
  });
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  expect(await screen.findByText("Arena schedule unavailable")).toBeInTheDocument();
  expect(screen.getByText("Bookings are briefly unavailable.")).toBeInTheDocument();  // a structured reason, read for its words
  expect(screen.getByTestId("arena-load-error")).toHaveTextContent("The bookings, and the actions on them, are hidden until the board loads. Use Refresh to try again.");
  expect(screen.queryByText("Lesson block")).toBeNull();
  for (const name of ["Archive", "Reserve", "Maintenance"]) expect(screen.queryByRole("button", { name })).toBeNull();
  serve({ blocks: [BLOCK] });
  fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
  expect(await screen.findByRole("button", { name: "Archive" })).toBeEnabled();
  expect(screen.queryByTestId("arena-load-error")).toBeNull();
});

test("an owner reading a board the barn hasn't published gets the server's reason, not a retry they can't use", async () => {
  mockUser.role = "horse_owner";
  api.get.mockImplementation((url) => url === "/arena-schedule-share"
    ? Promise.reject({ response: { status: 403, data: { detail: "Arena schedule sharing is not enabled" } } })
    : Promise.resolve({ data: [] }));
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  expect(await screen.findByText("Arena schedule sharing is not enabled")).toBeInTheDocument();
  expect(screen.queryByTestId("arena-load-error")).toBeNull();
});

test("a refresh that fails leaves the older board marked not current, with sharing off until a read succeeds", async () => {
  let bookings = () => Promise.resolve({ data: { records: [BLOCK] } });
  api.get.mockImplementation((url) => {
    if (url === "/onboarding/sources/arena-share") return Promise.resolve({ data: { data: { note: "" }, source_version: "s1" } });
    if (url === "/arena-schedule-share") return Promise.resolve({ data: { share: { title: "Spring board", enabled: true }, blocks: [] } });
    if (url === "/feature-modules/arena-schedule") return bookings();
    return Promise.resolve({ data: [] });
  });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("arena-publish")).toBeEnabled());
  expect(screen.getByTestId("arena-pause")).toBeEnabled();
  expect(screen.queryByTestId("arena-not-current")).toBeNull();

  bookings = () => Promise.reject({ response: { status: 503, data: { detail: "Bookings are briefly unavailable." } } });
  fireEvent.click(screen.getByTestId("arena-refresh"));
  expect(await screen.findByTestId("arena-not-current")).toHaveTextContent("Not current: the board couldn't be refreshed.");
  expect(screen.getByText("Spring board")).toBeInTheDocument();  // the older title, now marked
  for (const id of ["arena-publish", "arena-pause"]) expect(screen.getByTestId(id)).toBeDisabled();
  expect(screen.getByTestId("arena-share-note")).toBeEnabled();  // drafting the note goes on; only sharing waits

  let answer;
  bookings = () => new Promise((resolve) => { answer = resolve; });
  fireEvent.click(screen.getByTestId("arena-refresh"));
  await waitFor(() => expect(answer).toBeDefined());
  expect(screen.getByTestId("arena-publish")).toBeDisabled();  // not back until the read has succeeded
  await act(async () => { answer({ data: { records: [BLOCK] } }); });
  await waitFor(() => expect(screen.getByTestId("arena-publish")).toBeEnabled());
  expect(screen.getByTestId("arena-pause")).toBeEnabled();
  expect(screen.queryByTestId("arena-not-current")).toBeNull();
});

test("a manager moves a future linked booking through the row editor, with only its new arena", async () => {
  serve({ blocks: [{ ...BLOCK, data: { ...BLOCK.data, status: "lesson", lesson_id: "l1", lesson_start: "2099-01-02T10:00:00Z" } }] });
  mockExecute.mockResolvedValueOnce(null).mockResolvedValueOnce({ id: "b1" });
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Move to another arena" }));
  const field = screen.getByLabelText("Destination arena");
  const move = screen.getByRole("button", { name: "Move booking" });
  expect(move).toBeDisabled();
  fireEvent.change(field, {target: {value: " indoor "}});
  expect(move).toBeDisabled();
  fireEvent.change(field, {target: {value: "  South  ring  "}});
  fireEvent.click(move);
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("update", {target_id:"b1", data:{arena_name:"South ring"}}));
  expect(toast.success).not.toHaveBeenCalled();
  expect(field).toBeInTheDocument();
  fireEvent.click(move);
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Booking moved to South ring"));
});

test.each([
  ["horse_owner", true, "2099-01-02T10:00:00Z", "lesson"],
  ["barn_manager", false, "2099-01-02T10:00:00Z", "lesson"],
  ["barn_manager", true, "2000-01-02T10:00:00Z", "lesson"],
  ["barn_manager", true, "2099-01-02T10:00:00Z", "requested"],
])("relocation eligibility for %s with links %s, start %s and status %s", async (role, links, start, status) => {
  mockUser.role = role;
  const data = {...BLOCK.data, lesson_id:"l1", lesson_start:start, status};
  serve({links, blocks:[{id:"b1", data}], shared:[{id:"b1", ...data}]});
  render(<MemoryRouter><ArenaSchedule /></MemoryRouter>);
  await screen.findByTestId("arena-row-b1");
  expect(screen.queryByRole("button", {name:"Move to another arena"})).toBeNull();
});
