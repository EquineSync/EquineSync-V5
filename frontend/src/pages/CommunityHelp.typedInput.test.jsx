// Community Help with its real editor hooks and the real leave prompt: only the encrypted store and the server are
// simulated, so a visit can be ended and started again. Found on staging, 9 Dec 2026 (B24/B26 re-check): the page asked
// people to keep input they had not typed, and a decision after Refresh was refused once because the version sent was
// older than the rows shown.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockUser;
const mockSaved = new Map();   // the account's private copies, by adapter and subject; they outlive a visit
const mockWrites = [];
let mockOpening;   // a test may hold the read of the private copy open
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../components/CommunityHelpProgramsCard", () => () => null);
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("../lib/protectedDraftJournal", () => ({
  recoveryError: (error) => error.message,
  ProtectedDraftSession: class {
    constructor(options) { this.options = options; }
    async open({ adapter, subject_id: subject }) {
      this.id = `${adapter}:${subject}`; this.key = {};
      await mockOpening;
      const copy = mockSaved.get(this.id);
      this.options.onState({ status: copy ? "account" : "ready" });
      return copy ? { restored: true, value: JSON.parse(copy) } : { restored: false };
    }
    async write(value) { mockSaved.set(this.id, JSON.stringify(value)); mockWrites.push(this.id); return true; }
    async flush() { return true; }
    async discard() { mockSaved.delete(this.id); return true; }
    async complete() { mockSaved.delete(this.id); this.completed = true; return true; }
    async seal() { this.locked = true; this.key = null; return true; }
    state(status, error = null) { this.options.onState({ status, error }); }
    mirror() {}
    async retryMirror() { return true; }
  },
}));
import { api } from "../lib/api";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import CommunityHelp from "./CommunityHelp";

const OWNER = { id: "owner-1", role: "horse_owner", barn_id: "barn-1" };
const MANAGER = { id: "mgr-1", role: "barn_manager", barn_id: "barn-1" };
const ALERT = "care_editor_community_alert:barn-1", REVIEW = "care_editor_community_review:barn-1";
const settings = {
  facility: { enabled: true }, trainer_programs: [], my_trainer_program: null, membership: { eligible: true, opted_in: true },
  scope: { mode: "facility", covered_by: "facility", horse_ids: null, trainer_user_ids: [] }, policy: {}, can_manage_facility: false,
};
const task = { id: "t-1", title: "Morning feed", category: "feed", linked_horse_ids: ["horse-1"],
  scheduled_at: "2026-12-09T12:00:00Z", status: "scheduled", community_review_state: null, community_report_id: null };
const report = (id, more = {}) => ({ id, task_id: `task-${id}`, task_title: `Task ${id}`, reported_by_name: "Rae", reported_by_role: "rider",
  linked_horse_ids: ["horse-1"], outcome: "done", reported_at: "2026-12-09T13:00:00Z", status: "pending_community_review", can_review: true, ...more });

let server, leave;
const queue = () => ({ reports: server.reports, alerts: server.alerts, recent_decisions: [], horses: { "horse-1": "Valencia" },
  counts: { pending_reports: server.reports.length, open_alerts: server.alerts.length, escalated_alerts: 0 },
  escalation: { hours: 24, automation_enabled: true } });
const board = () => ({ scope: { ...settings.scope, opted_in: true }, horses: { "horse-1": "Valencia", "horse-2": "Ladybug" },
  alertable_horses: server.horses, can_alert: true, tasks: server.tasks, report_task_ids: server.tasks.map((t) => t.id),
  my_reports: server.mine, my_alerts: [] });
const changed = { response: { status: 409, data: { detail: { code: "editor_command_rejected",
  message: "The source changed. Keep your private input and review the current record before submitting." } } } };

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  mockSaved.clear(); mockWrites.length = 0; mockOpening = undefined; leave = jest.fn();
  server = { version: 1, reads: [], reports: [report("r1"), report("r2")], alerts: [], tasks: [task], mine: [], refuse: null,
    horses: [{ id: "horse-1", name: "Valencia" }, { id: "horse-2", name: "Ladybug" }] };
  api.get.mockReset(); api.post.mockReset();
  api.get.mockImplementation(async (url, config) => {
    if (url === "/community-help/settings") return { data: { ...settings, can_manage_facility: mockUser.role === "barn_manager" } };
    if (url === "/community-help/capabilities") return { data: { v2: false, unavailable: {} } };
    if (url === "/community-help/board") return { data: board() };
    if (url === "/community-help/review-queue") { server.reads.push("rows"); return { data: queue() }; }
    if (url.startsWith("/community-help/editor-sources/")) {
      const version = `v${server.version}`;
      if (url.endsWith("community_review")) server.reads.push(version);
      return { data: { source_version: version, ...(config?.params?.review ? { review: [{ label: "community help reports",
        values: { id: "0b1c-raw-id", created_at: "2026-12-09T13:00:00+00:00" } }] } : {}) } };
    }
    throw new Error(`unexpected read ${url}`);
  });
  api.post.mockImplementation(async (url, body) => {
    const [, adapter, action] = url.match(/editor-commands\/([^/]+)\/([^/]+)$/);
    if (body.base_version !== `v${server.version}`) throw changed;
    server.version += 1;
    if (adapter === "care_editor_community_review") server.reports = server.reports.filter((r) => r.id !== body.data.record_id);
    return { data: { state: "completed", adapter, action, request_id: body.request_id, result: { ok: true, route: "trainer" } } };
  });
});

function Leave() {
  const { requestLeave } = useInputRecovery();
  return <button type="button" onClick={() => requestLeave(leave)}>Leave this page</button>;
}
const visit = (user) => {
  mockUser = user;
  return render(<MemoryRouter><InputRecoveryProvider><Leave /><CommunityHelp /></InputRecoveryProvider></MemoryRouter>);
};
const ready = (button) => waitFor(() => expect(button()).toBeEnabled());
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const leaves = async (asks) => {
  await settle();
  fireEvent.click(screen.getByText("Leave this page")); await settle();
  if (asks) { expect(screen.getByRole("alertdialog")).toHaveTextContent("Keep your input"); expect(leave).not.toHaveBeenCalled(); }
  else { expect(screen.queryByRole("alertdialog")).toBeNull(); expect(leave).toHaveBeenCalledTimes(1); }
};
const sendAlert = () => screen.getByTestId("community-help-alert-send");
const message = () => screen.getByPlaceholderText("What did you observe?");
const note = (id) => within(screen.getByTestId(`community-help-review-${id}`)).getByPlaceholderText(/Reviewer note/);
const approve = (id) => within(screen.getByTestId(`community-help-review-${id}`)).getByRole("button", { name: /Approve/ });
const sent = () => api.post.mock.calls.filter(([url]) => url.includes("/editor-commands/"));

describe("input nobody typed is never asked about", () => {
  test("a member who opens the page and leaves is not asked, and nothing is saved for them", async () => {
    visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    await leaves(false);
    expect(mockWrites).toEqual([]);
  });

  test("words typed into the alert are still asked about, and are there on the next visit", async () => {
    const first = visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    fireEvent.change(message(), { target: { value: "Cut on the near fore" } });
    await leaves(true);
    first.unmount();
    visit(OWNER);
    await waitFor(() => expect(message()).toHaveValue("Cut on the near fore"));
    expect(screen.getByTestId("community-help-alert")).toHaveTextContent("Saved input restored");
  });

  test("after an alert is sent, neither this visit nor the next asks, and the words do not come back", async () => {
    const first = visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    fireEvent.change(message(), { target: { value: "Cut on the near fore" } });
    fireEvent.click(sendAlert());
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0][1].data).toEqual({ horse_id: "horse-1", kind: "issue", message: "Cut on the near fore" });
    await waitFor(() => expect(message()).toHaveValue(""));
    await leaves(false);
    first.unmount(); leave.mockClear();
    visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    expect(message()).toHaveValue("");
    await leaves(false);
  });

  test("a blank copy an earlier visit saved neither blocks the alert nor is asked about", async () => {
    mockSaved.set(ALERT, JSON.stringify({ acknowledged: null, submittedAction: null, baseVersion: "v0", pendingCreate: null,
      form: { horseId: "horse-1", kind: "issue", message: "" } }));
    visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    expect(screen.getByTestId("community-help-alert")).not.toHaveTextContent("Saved input restored");
    await leaves(false);
    fireEvent.change(message(), { target: { value: "Loose shoe" } });
    fireEvent.click(sendAlert());
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0][1].base_version).toBe("v1");   // nothing was typed against v0, so this is not held to it
  });

  test("words typed before an earlier blank copy has been read are kept, not held up as a conflict", async () => {
    mockSaved.set(ALERT, JSON.stringify({ acknowledged: null, submittedAction: null, baseVersion: "v0", pendingCreate: null,
      form: { horseId: "horse-1", kind: "issue", message: "" } }));
    let opened; mockOpening = new Promise((resolve) => { opened = resolve; });
    const first = visit(OWNER);
    await screen.findByTestId("community-help-alert");
    fireEvent.change(message(), { target: { value: "Loose shoe" } });
    await act(async () => { opened(); });
    await ready(sendAlert);
    expect(screen.getByTestId("community-help-alert")).not.toHaveTextContent("conflict");
    expect(message()).toHaveValue("Loose shoe");
    await leaves(true);
    first.unmount(); mockOpening = undefined;
    visit(OWNER);
    await waitFor(() => expect(message()).toHaveValue("Loose shoe"));
  });

  test("words that were typed and then deleted do not come back on the next visit", async () => {
    const first = visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    fireEvent.change(message(), { target: { value: "Cut on" } }); await settle();
    fireEvent.change(message(), { target: { value: "" } });
    await leaves(false);
    first.unmount();
    visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    expect(message()).toHaveValue("");
  });

  test("typed words stay with the horse they were typed under when a refresh lists another horse first", async () => {
    visit(OWNER);
    await screen.findByTestId("community-help-alert"); await ready(sendAlert);
    expect(screen.getByTestId("community-help-alert-horse")).toHaveValue("horse-1");
    fireEvent.change(message(), { target: { value: "Cut on the near fore" } });
    server.horses = [{ id: "horse-0", name: "Ash" }, ...server.horses];
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await screen.findByRole("option", { name: "Ash" });
    expect(screen.getByTestId("community-help-alert-horse")).toHaveValue("horse-1");
    await ready(sendAlert);
    fireEvent.click(sendAlert());
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0][1].data.horse_id).toBe("horse-1");
  });

  test("a member's sent report note is not asked about and does not come back", async () => {
    const first = visit(OWNER);
    const did = () => screen.getByTestId("community-help-report-t-1");
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    const box = () => screen.getByPlaceholderText(/Optional note/);
    fireEvent.change(box(), { target: { value: "Left a flake over" } });
    fireEvent.click(did());
    await waitFor(() => expect(sent()).toHaveLength(1));
    await waitFor(() => expect(box()).toHaveValue(""));
    await leaves(false);
    first.unmount(); leave.mockClear();
    visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    expect(box()).toHaveValue("");
    await leaves(false);
  });

  test("a reviewer is not asked after a decision, now or on the next visit, and the note does not come back", async () => {
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Thanks" } });
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull());
    await leaves(false);
    first.unmount(); leave.mockClear();
    server.reports = [report("r1"), report("r2")];   // the member appealed: r1 is back in the queue
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    expect(note("r1")).toHaveValue("");
    await leaves(false);
  });

  test("a note typed on another report is still asked about after a decision, and is kept", async () => {
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r2"), { target: { value: "Which field?" } });
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull());
    await leaves(true);
    first.unmount();
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r2");
    await waitFor(() => expect(note("r2")).toHaveValue("Which field?"));
  });

  test("a note on a report someone else has decided is not asked about: it is on no screen", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Which field?" } });
    server.reports = [report("r2")]; server.version += 1;
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull());
    await leaves(false);
  });

  test("a decision whose answer was lost is still asked about, with nothing typed", async () => {
    api.post.mockRejectedValue(new Error("Lost response"));
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await screen.findByRole("button", { name: "Check saved action" });
    await leaves(true);
  });
});

describe("a decision is checked against the rows on screen", () => {
  test("a blank copy from an earlier visit does not hold the first decision to its old version", async () => {
    mockSaved.set(REVIEW, JSON.stringify({ acknowledged: null, submittedAction: null, baseVersion: "v0", pendingCreate: null, form: { notes: { r9: "" } } }));
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0][1].base_version).toBe("v1");
  });

  test("a restored note keeps the version it was typed against until the reviewer looks again", async () => {
    mockSaved.set(REVIEW, JSON.stringify({ acknowledged: null, submittedAction: null, baseVersion: "v0", pendingCreate: null, form: { notes: { r1: "Which field?" } } }));
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    expect(note("r1")).toHaveValue("Which field?");
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0][1].base_version).toBe("v0");
  });

  test("Refresh reads the version, then the rows, and the next decision is not refused", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    server.version = 7; server.reports = [report("r1"), report("r3")]; server.reads.length = 0;
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await screen.findByTestId("community-help-review-r3"); await ready(() => approve("r3"));
    expect(server.reads).toEqual(["v7", "rows"]);
    fireEvent.click(approve("r3"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r3")).toBeNull());
    expect(sent()).toHaveLength(1);
    expect(screen.queryByText(/The source changed/)).toBeNull();
  });

  test("while the rows are read again, and after that read fails, no decision can be sent", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    const rest = api.get.getMockImplementation(); let fail;
    api.get.mockImplementation((url, config) => (url === "/community-help/review-queue"
      ? new Promise((_resolve, reject) => { fail = reject; }) : rest(url, config)));
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await waitFor(() => expect(fail).toBeTruthy());
    expect(approve("r1")).toBeDisabled();
    await act(async () => { fail({ response: { status: 503, data: { detail: "The queue is briefly unavailable." } } }); });
    expect(await screen.findByText("The queue is briefly unavailable.")).toBeInTheDocument();
    expect(approve("r1")).toBeDisabled();
    api.get.mockImplementation(rest);
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await ready(() => approve("r1"));
  });

  test("when the queue cannot be read, the program switches are still there", async () => {
    const rest = api.get.getMockImplementation();
    api.get.mockImplementation((url, config) => (url === "/community-help/review-queue"
      ? Promise.reject({ response: { status: 503, data: { detail: "The queue is briefly unavailable." } } }) : rest(url, config)));
    visit(MANAGER);
    expect(await screen.findByText("The queue is briefly unavailable.")).toBeInTheDocument();
    expect(screen.getByTestId("community-help-facility-toggle")).toBeEnabled();
  });

  test("an older read of the rows answering last never replaces the newer rows", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    const rest = api.get.getMockImplementation(); const late = [];
    api.get.mockImplementation((url, config) => (url === "/community-help/review-queue"
      ? new Promise((resolve) => late.push(resolve)) : rest(url, config)));
    api.put.mockResolvedValue({ data: {} });
    const refresh = screen.getByTestId("community-help-refresh");
    fireEvent.click(refresh); await waitFor(() => expect(late).toHaveLength(1));
    fireEvent.click(screen.getByTestId("community-help-facility-toggle")); await waitFor(() => expect(late).toHaveLength(2));
    await act(async () => { late[1]({ data: { ...queue(), reports: [report("r5")] } }); });
    await screen.findByTestId("community-help-review-r5");
    await act(async () => { late[0]({ data: queue() }); });
    expect(screen.getByTestId("community-help-review-r5")).toBeInTheDocument();
    expect(screen.queryByTestId("community-help-review-r1")).toBeNull();
  });

  test("after a refusal, the review button brings the rows up to date, keeps the typed note and shows no raw ids", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Thanks" } });
    server.version = 4; server.reports = [report("r1"), report("r6")];   // someone else changed the queue
    fireEvent.click(approve("r1"));
    fireEvent.click(await screen.findByRole("button", { name: "Review current saved information" }));
    await screen.findByTestId("community-help-review-r6");
    expect(screen.queryByTestId("care-source-review")).toBeNull();
    expect(document.body).not.toHaveTextContent("0b1c-raw-id");
    expect(screen.queryByText(/The source changed/)).toBeNull();
    expect(note("r1")).toHaveValue("Thanks");
    await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(sent()).toHaveLength(2));
    expect(sent()[1][1]).toMatchObject({ base_version: "v4", data: { record_id: "r1", note: "Thanks" } });
  });

  test("a held decision confirmed later reads the version, then the rows, and no version after them", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    api.post.mockRejectedValueOnce(new Error("Lost response"));
    fireEvent.click(approve("r1"));
    const check = await screen.findByRole("button", { name: "Check saved action" });
    const held = sent()[0][1].request_id; const rest = api.get.getMockImplementation();
    api.get.mockImplementation((url, config) => (url.includes(`/approve/${held}`)
      ? Promise.resolve({ data: { state: "completed", adapter: "care_editor_community_review", action: "approve", request_id: held, result: { ok: true } } })
      : rest(url, config)));
    server.version = 2; server.reports = [report("r2")]; server.reads.length = 0;
    fireEvent.click(check);
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull()); await settle();
    expect(server.reads).toEqual(["v2", "rows"]);
  });

  test("a report that was not approved can be sent again after Refresh without a refusal", async () => {
    visit(OWNER);
    const did = () => screen.getByTestId("community-help-report-t-1");
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    server.tasks = [{ ...task, community_review_state: "pending" }]; server.version = 2;
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await within(screen.getByTestId("community-help-task-t-1")).findByTestId("community-help-pending");
    server.tasks = [task]; server.version = 3;   // not approved: the task is open again, at a new version
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await screen.findByTestId("community-help-report-t-1"); await settle(); await ready(did);
    fireEvent.click(did());
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0][1].base_version).toBe("v3");
  });

  test("a refused report can be reviewed from its own row: no raw ids, and the note stays", async () => {
    visit(OWNER);
    const did = () => screen.getByTestId("community-help-report-t-1");
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    fireEvent.change(screen.getByPlaceholderText(/Optional note/), { target: { value: "Left a flake over" } });
    server.version = 5;   // staff changed something this row does not show
    fireEvent.click(did());
    fireEvent.click(await screen.findByRole("button", { name: "Review current saved information" }));
    await settle(); await ready(did);
    expect(screen.queryByTestId("care-source-review")).toBeNull();
    expect(screen.queryByText(/The source changed/)).toBeNull();
    expect(screen.getByPlaceholderText(/Optional note/)).toHaveValue("Left a flake over");
    fireEvent.click(did());
    await waitFor(() => expect(sent()).toHaveLength(2));
    expect(sent()[1][1]).toMatchObject({ base_version: "v5", data: { notes: "Left a flake over" } });
  });
});
