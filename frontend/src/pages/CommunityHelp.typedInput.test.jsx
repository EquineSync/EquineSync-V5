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
let mockSlow = 0;  // or make each write take this many ms; writes queue one behind another, as in the real store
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
    write(value) {
      const copy = JSON.stringify(value); mockWrites.push(this.id);
      const put = () => { mockSaved.set(this.id, copy); return true; };
      if (!mockSlow) return Promise.resolve(put());
      this.chain = (this.chain || Promise.resolve()).then(() => new Promise((resolve) => setTimeout(resolve, mockSlow))).then(put);
      return this.chain;
    }
    async flush() { await this.chain; return true; }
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
  mockSaved.clear(); mockWrites.length = 0; mockOpening = undefined; mockSlow = 0; leave = jest.fn();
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
  if (asks) { expect(screen.getByRole("alertdialog")).toHaveTextContent("Keep Your Input"); expect(leave).not.toHaveBeenCalled(); }
  else { expect(screen.queryByRole("alertdialog")).toBeNull(); expect(leave).toHaveBeenCalledTimes(1); }
};
const sendAlert = () => screen.getByTestId("community-help-alert-send");
const message = () => screen.getByPlaceholderText("What did you observe?");
const note = (id) => within(screen.getByTestId(`community-help-review-${id}`)).getByPlaceholderText(/Reviewer note/);
const approve = (id) => within(screen.getByTestId(`community-help-review-${id}`)).getByRole("button", { name: /Approve/ });
const reject = (id) => within(screen.getByTestId(`community-help-review-${id}`)).getByRole("button", { name: /Not approved/ });
const did = () => screen.getByTestId("community-help-report-t-1");
const taskNote = () => screen.queryByPlaceholderText(/Optional note/);
const checkSaved = () => screen.findByRole("button", { name: "Check saved action" });
const stored = async () => act(async () => { await new Promise((resolve) => setTimeout(resolve, mockSlow * 6)); });   // every queued write is done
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
    fireEvent.change(note("r1"), { target: { value: "Still empty" } });
    fireEvent.click(reject("r1"));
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
    await checkSaved();
    await leaves(true);
  });

  test("a decision not confirmed when the page was left is still held on the next visit, with nothing typed", async () => {
    api.post.mockRejectedValue(new Error("Lost response"));
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await checkSaved(); await settle();
    first.unmount();
    visit(MANAGER);
    expect(await checkSaved()).toBeInTheDocument();
    expect(approve("r1")).toBeDisabled();
    await leaves(true);
    expect(sent()).toHaveLength(1);
  });

  // The page renders while an action's outcome is being saved, and with quick saves just after it; neither render knows
  // the outcome yet, and what it holds must not be kept after the outcome.
  test.each([1, 4, 15])("with nothing typed, a decision that went through is not held on the next visit (each save takes %i ms)", async (ms) => {
    mockSlow = ms;
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull());
    await ready(() => approve("r2")); await stored();
    first.unmount();
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r2"); await ready(() => approve("r2"));
    expect(screen.queryByRole("button", { name: "Check saved action" })).toBeNull();
    await leaves(false);
  });

  test("with nothing typed, a report that went through is not held on the next visit", async () => {
    mockSlow = 15;
    const first = visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    fireEvent.click(did());
    await waitFor(() => expect(sent()).toHaveLength(1)); await ready(did); await stored();
    first.unmount();
    visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    expect(screen.queryByRole("button", { name: "Check saved action" })).toBeNull();
    await leaves(false);
  });

  test("a held decision that Check saved action finds recorded is not held again on a later visit", async () => {
    mockSlow = 4;
    let request;
    api.post.mockImplementation(async (url, body) => { request = { url, id: body.request_id }; throw new Error("Lost response"); });
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await checkSaved(); await stored();
    first.unmount();
    const read = api.get.getMockImplementation();
    api.get.mockImplementation(async (url, config) => (url === `${request.url}/${request.id}`
      ? { data: { state: "completed", adapter: "care_editor_community_review", action: "approve", request_id: request.id, result: { ok: true } } } : read(url, config)));
    server.reports = [report("r2")]; server.version += 1;   // it had gone through
    const second = visit(MANAGER);
    fireEvent.click(await checkSaved());
    await ready(() => approve("r2")); await stored();
    second.unmount();
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r2"); await ready(() => approve("r2"));
    expect(screen.queryByRole("button", { name: "Check saved action" })).toBeNull();
  });

  // With nothing typed, the busy page renders again while the held action is still being written; that render must not
  // write over it.
  test("with nothing typed, a different answer after a refusal is held on the next visit when its own answer was lost", async () => {
    mockSlow = 15;
    const first = visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    api.post.mockRejectedValueOnce(changed);
    fireEvent.click(did());
    await screen.findByText(/The source changed/); await ready(did); await stored();
    api.post.mockRejectedValue(new Error("Lost response"));
    fireEvent.click(screen.getByRole("button", { name: "Partly done" }));
    await checkSaved(); await stored();
    expect(sent()).toHaveLength(2);
    first.unmount();
    visit(OWNER);
    expect(await checkSaved()).toBeInTheDocument();
    expect(did()).toBeDisabled();
  });

  test("with nothing typed, Refresh after a decision leaves the private copy alone", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull()); await ready(() => approve("r2"));
    await settle(); const writes = mockWrites.length;
    expect(writes).toBeGreaterThan(0);
    server.version += 1; server.reports = [report("r2"), report("r7")];
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await screen.findByTestId("community-help-review-r7"); await ready(() => approve("r7")); await settle();
    expect(mockWrites).toHaveLength(writes);   // another tab may be typing into it
  });

  test("a note on a task someone else has reported is not asked about: it is on no screen", async () => {
    visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    fireEvent.change(taskNote(), { target: { value: "Left a flake over" } });
    server.tasks = [{ ...task, community_review_state: "pending" }]; server.version += 1;
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await waitFor(() => expect(taskNote()).toBeNull());
    await leaves(false);
  });

  test("a note on a report the reviewer may no longer decide is not asked about: its box is gone", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Which field?" } });
    server.reports = [report("r1", { can_review: false }), report("r2")]; server.version += 1;   // they recused themselves elsewhere
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await screen.findByTestId("community-help-barred-r1");
    await leaves(false);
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

  test("while the tasks are read again, none can be reported", async () => {
    visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    const rest = api.get.getMockImplementation(); let answer;
    api.get.mockImplementation((url, config) => (url === "/community-help/board" ? new Promise((resolve) => { answer = resolve; }) : rest(url, config)));
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await waitFor(() => expect(answer).toBeTruthy()); await settle();
    expect(did()).toBeDisabled();
    expect(screen.getByRole("button", { name: "Partly done" })).toBeDisabled();
    await act(async () => { answer({ data: board() }); });
    await ready(did);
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

  // Refresh and the member's own opt-in button can overlap; the answers below come back in the wrong order.
  test.each([
    ["settings", "/community-help/settings", () => ({ ...settings, membership: { eligible: true, opted_in: false } }), () => settings,
      () => expect(screen.getByTestId("community-help-opt-in")).toHaveTextContent(/out/i)],
    ["capabilities", "/community-help/capabilities", () => ({ v2: true, unavailable: { old: "An older answer" } }), () => ({ v2: false, unavailable: {} }),
      () => expect(screen.queryByTestId("community-help-unavailable")).toBeNull()],
    ["tasks", "/community-help/board", () => ({ ...board(), tasks: [{ ...task, title: "Older feed" }] }), () => ({ ...board(), tasks: [{ ...task, title: "Newer feed" }] }),
      () => expect(screen.getByTestId("community-help-task-t-1")).toHaveTextContent("Newer feed")],
  ])("an older read of the %s answering last changes nothing", async (_name, held, older, newer, shows) => {
    visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did);
    const rest = api.get.getMockImplementation(); const late = [];
    api.get.mockImplementation((url, config) => (url === held ? new Promise((resolve) => late.push(resolve)) : rest(url, config)));
    api.put.mockResolvedValue({ data: {} });
    const optIn = screen.getByTestId("community-help-opt-in");
    fireEvent.click(screen.getByTestId("community-help-refresh")); await waitFor(() => expect(late).toHaveLength(1));
    fireEvent.click(optIn); await waitFor(() => expect(late).toHaveLength(2));
    await act(async () => { late[1]({ data: newer() }); }); await settle();
    await act(async () => { late[0]({ data: older() }); }); await settle();
    shows();
  });

  test("rows read after an own alert wait for the versions a Refresh is still reading", async () => {
    visit(OWNER);
    await screen.findByTestId("community-help-task-t-1"); await ready(did); await ready(sendAlert);
    const rest = api.get.getMockImplementation(); let version; const order = [];
    fireEvent.change(message(), { target: { value: "Loose shoe" } });
    let confirm; const post = api.post.getMockImplementation();
    api.post.mockImplementation((...args) => new Promise((resolve) => { confirm = () => resolve(post(...args)); }));
    fireEvent.click(sendAlert()); await waitFor(() => expect(confirm).toBeTruthy());
    api.get.mockImplementation(async (url, config) => {
      if (url === "/community-help/board") order.push("rows");
      if (url.endsWith("community_task")) { await new Promise((resolve) => { version = resolve; }); order.push("task version"); }
      return rest(url, config);
    });
    fireEvent.click(screen.getByTestId("community-help-refresh")); await waitFor(() => expect(version).toBeTruthy());
    await act(async () => { confirm(); }); await waitFor(() => expect(message()).toHaveValue("")); await settle();
    expect(order).toEqual([]);
    await act(async () => { version(); }); await waitFor(() => expect(order).toContain("rows"));
    expect(order).toEqual(["task version", "rows"]);
    await ready(did);
  });

  test("after a refusal, Refresh takes the message away and keeps the typed note", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Thanks" } });
    server.version = 4;
    fireEvent.click(approve("r1"));
    await screen.findByText(/The source changed/); await ready(() => approve("r1"));
    fireEvent.click(screen.getByTestId("community-help-refresh"));
    await waitFor(() => expect(screen.queryByText(/The source changed/)).toBeNull());
    expect(note("r1")).toHaveValue("Thanks");
    await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(sent()).toHaveLength(2));
    expect(sent()[1][1].base_version).toBe("v4");
  });

  // The alert can be sent while the rows are read; its refusal is the only sign that it was not.
  test.each([["Refresh", () => screen.getByTestId("community-help-refresh")],
    ["the review button", () => within(screen.getByTestId("community-help-alert")).getByRole("button", { name: /Review current/ })]])(
    "an alert refused while %s is reading the rows still says so afterwards", async (_name, button) => {
      visit(OWNER);
      await screen.findByTestId("community-help-task-t-1"); await ready(sendAlert);
      fireEvent.change(message(), { target: { value: "Loose shoe" } });
      server.version = 4; fireEvent.click(sendAlert()); await screen.findByText(/The source changed/); await ready(sendAlert);
      const rest = api.get.getMockImplementation(); let answer;
      api.get.mockImplementation((url, config) => (url === "/community-help/board" ? new Promise((resolve) => { answer = resolve; }) : rest(url, config)));
      fireEvent.click(button()); await waitFor(() => expect(answer).toBeTruthy());
      expect(screen.queryByText(/The source changed/)).toBeNull();
      api.post.mockRejectedValue({ response: { status: 403, data: { detail: { code: "editor_command_rejected", message: "You are no longer opted in." } } } });
      await ready(sendAlert); fireEvent.click(sendAlert()); await screen.findByText("You are no longer opted in.");
      await act(async () => { answer({ data: board() }); }); await ready(did); await settle();
      expect(screen.getByText("You are no longer opted in.")).toBeInTheDocument();
      expect(message()).toHaveValue("Loose shoe");
    });

  test("a decision refused while an escalation check runs still says so when the check is done", async () => {
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    const rest = api.post.getMockImplementation(); let done;
    api.post.mockImplementation((url, body) => (url === "/community-help/escalations/run" ? new Promise((resolve) => { done = resolve; }) : rest(url, body)));
    fireEvent.click(screen.getByTestId("community-help-run-escalations")); await waitFor(() => expect(done).toBeTruthy());
    server.version = 4;   // the check changed the alerts, which are part of the version
    fireEvent.click(approve("r1")); await screen.findByText(/The source changed/); await ready(() => approve("r1"));
    server.reads.length = 0;
    await act(async () => { done({ data: { stats: { scanned: 1, escalated: 1 } } }); });
    await waitFor(() => expect(server.reads).toEqual(["v4", "rows"])); await ready(() => approve("r1")); await settle();
    expect(screen.getByText(/The source changed/)).toBeInTheDocument();
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull());
  });

  test("after a lost answer, Refresh leaves the message and the held decision", async () => {
    api.post.mockRejectedValue(new Error("Lost response"));
    visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.click(approve("r1"));
    await checkSaved(); expect(screen.getByText("Lost response")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("community-help-refresh")); await settle(); await settle();
    expect(screen.getByText("Lost response")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check saved action" })).toBeInTheDocument();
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

describe("a decision that was sent is never lost from the private copy, and one that never arrived can be withdrawn", () => {
  const copy = () => JSON.parse(mockSaved.get(REVIEW) || "{}");
  const wait = (ms) => act(async () => { await new Promise((resolve) => setTimeout(resolve, ms)); });
  // Reloading stops the writes still queued: the next visit finds what was stored at that moment.
  const reload = async (view) => {
    const stored_ = [...mockSaved]; view.unmount(); await stored();
    mockSaved.clear(); stored_.forEach(([id, value]) => mockSaved.set(id, value));
    return visit(MANAGER);
  };

  test.each([1, 4, 15])("with words typed, at no moment after it is sent is it missing (each save takes %i ms)", async (ms) => {
    mockSlow = ms;
    api.post.mockImplementation(() => new Promise(() => {}));   // sent, and no answer yet
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Which field?" } }); await stored();
    fireEvent.click(approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Which field? The far one" } });   // still typing
    await waitFor(() => expect(sent()).toHaveLength(1));
    const id = sent()[0][1].request_id, seen = [];
    for (let turn = 0; turn < 30; turn += 1) { seen.push(copy().pendingCreate?.request_id || "missing"); await wait(2); }
    expect([...new Set(seen)]).toEqual([id]);
    await stored();
    expect(copy().form.notes.r1).toBe("Which field? The far one");
    await reload(first);
    expect(await checkSaved()).toBeInTheDocument();
    expect(approve("r1")).toBeDisabled();
    expect(note("r1")).toHaveValue("Which field? The far one");
    expect(sent()).toHaveLength(1);
  });

  test("one that never arrived is withdrawn after Check, the note is kept, and the next visit is not held", async () => {
    mockSlow = 4;
    const decide = api.post.getMockImplementation(), read = api.get.getMockImplementation();
    const bodies = [];
    api.post.mockImplementation(async (url, body) => {
      if (!url.endsWith("/withdraw")) throw new Error("Network Error");
      bodies.push(body);
      return { data: { state: "withdrawn", rejection_code: "withdrawn_before_claim", request_id: body.request_id,
        adapter: "care_editor_community_review", action: "approve", message: "This action was not sent. Your input is still here." } };
    });
    api.get.mockImplementation(async (url, config) => {
      if (url.includes("/editor-commands/")) throw { response: { status: 404, data: { detail: { code: "editor_receipt_unknown", can_withdraw: true,
        message: "The original action has no available receipt. Keep this input held." } } } };
      return read(url, config);
    });
    const first = visit(MANAGER);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    fireEvent.change(note("r1"), { target: { value: "Which field?" } }); await stored();
    fireEvent.click(approve("r1"));
    const check = await checkSaved(); await stored();
    expect(screen.queryByRole("button", { name: "Withdraw this action" })).toBeNull();
    fireEvent.click(check);
    const withdraw = await screen.findByRole("button", { name: "Withdraw this action" });
    expect(screen.getByText("The original action has no available receipt.")).toBeInTheDocument();
    expect(screen.queryByText(/Keep this input held/)).toBeNull();
    fireEvent.click(withdraw);
    await screen.findByText("This action was not sent. Your input is still here.");
    expect(bodies).toEqual([{ request_id: sent()[0][1].request_id, barn_id: "barn-1", context: sent()[0][1].context }]);
    expect(note("r1")).toHaveValue("Which field?");
    const second = await reload(first);
    await screen.findByTestId("community-help-review-r1"); await ready(() => approve("r1"));
    expect(screen.queryByRole("button", { name: "Check saved action" })).toBeNull();
    expect(note("r1")).toHaveValue("Which field?");
    // Sent again, it is a new action and goes through.
    api.post.mockImplementation(decide); const before = sent().length;
    fireEvent.click(approve("r1"));
    await waitFor(() => expect(screen.queryByTestId("community-help-review-r1")).toBeNull());
    expect(sent()).toHaveLength(before + 1);
    expect(sent()[before][1].request_id).not.toBe(bodies[0].request_id);
    second.unmount();
  });
});
