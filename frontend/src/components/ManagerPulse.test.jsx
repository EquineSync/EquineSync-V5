// FF-29-R005 PR 1 (COMMS_FEATURES=manager_pulse): barn management's pulse on Today. Each source says when it was read;
// each item keeps the reader's notice, the acknowledgment, a response and the work itself apart, in words, with a link
// to where it lives. With the switch off (404) or for anyone else, nothing shows.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ManagerPulse from "./ManagerPulse";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
// What the real route returned: backend/tests/test_ff29_r005_manager_pulse.py keeps this file true.
import served from "./__fixtures__/manager_pulse.json";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDateTime: (s) => `[${s}]` }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/barnTime", () => ({ barnTime: (value, zone) => `{${value} ${zone}}` }));
jest.mock("../lib/loginReturn", () => ({ redirectToLoginAfterExpiry: jest.fn() }));

const clone = (v) => JSON.parse(JSON.stringify(v));
const source = (view, key) => view.sources.find((s) => s.key === key);
const byStatus = (view, key, status) => source(view, key).items.find((i) => i.status === status);
let view;
beforeEach(() => {
  jest.clearAllMocks();
  view = clone(served);
  useAuth.mockReturnValue({ user: { id: "mgr", role: "barn_manager", barn_id: "barn_pulse" } });
  api.get.mockImplementation(() => Promise.resolve({ data: view }));
});
const show = () => render(<MemoryRouter><ManagerPulse timezone="America/Denver" /></MemoryRouter>);
const row = (item) => screen.getByTestId(`manager-pulse-item-${item.id}`);

test("each source is listed with when it was read", async () => {
  show();
  await screen.findByText("Manager Pulse");
  // Pinned to this account and barn, as Today's own reads are, so it is never sent for another session's.
  expect(api.get).toHaveBeenCalledWith("/manager-pulse",
    expect.objectContaining({ timeout: 15000, _expectedUser: "mgr", _expectedBarn: "barn_pulse" }));
  for (const s of view.sources) {
    const part = screen.getByTestId(`manager-pulse-source-${s.key}`);
    expect(within(part).getByText(s.label)).toBeInTheDocument();
    // On the barn's clock, as Today's other cards say when they read (WidgetReadNote).
    expect(part).toHaveTextContent(`As of {${s.as_of} America/Denver}`);
  }
});

test("a miss keeps the action taken and why, the reader's notice and the open task apart", async () => {
  show();
  const acked = byStatus(view, "missed_care", "acknowledged");
  const line = await waitFor(() => row(acked));
  expect(line).toHaveTextContent("Evening hay");
  expect(line).toHaveTextContent("Juniper");
  expect(line).toHaveTextContent(`Acknowledged by Mgr {${acked.acknowledged.at} America/Denver}`);
  // Every time in the card is on the barn's clock, as its "As of" is.
  expect(line).toHaveTextContent(`Since {${acked.since} America/Denver}`);
  expect(line).toHaveTextContent("Action taken: Fed by hand at 7pm");
  expect(line).toHaveTextContent("Why: Short-staffed at feed time");
  expect(line).toHaveTextContent("Your notice: unread");
  expect(line).toHaveTextContent("Task still open");
  // Acknowledged, there is nothing left to open on Today's missed-care list.
  expect(within(line).queryByRole("link")).toBeNull();
  const missed = byStatus(view, "missed_care", "missed");
  expect(row(missed)).toHaveTextContent("Missed, not yet acknowledged");
  expect(row(missed)).toHaveTextContent("Your notice: unread");
});

test("a reader who was sent no notice is told so", async () => {
  const missed = byStatus(view, "missed_care", "missed");
  missed.notice = "none";
  show();
  expect(await waitFor(() => row(missed))).toHaveTextContent("You weren't sent a notice about this");
});

test.each([["skipped", "Task skipped"], ["cancelled", "Task cancelled"]])("a %s task says so, not done", async (work, words) => {
  const missed = byStatus(view, "missed_care", "missed");
  missed.work = work;
  show();
  const line = await waitFor(() => row(missed));
  expect(line).toHaveTextContent(words);
  expect(line).not.toHaveTextContent("Task done");
});

test("a read notice and a finished task read as such, and nothing else changes", async () => {
  const acked = byStatus(view, "missed_care", "acknowledged");
  acked.notice = "read";
  acked.work = "completed";
  show();
  const line = await waitFor(() => row(acked));
  expect(line).toHaveTextContent("Your notice: read");
  expect(line).toHaveTextContent("Task done");
  expect(line).toHaveTextContent("Action taken: Fed by hand at 7pm");
});

test("care alerts and owner requests say they send no notice, and keep acknowledged and responded apart", async () => {
  show();
  const open = byStatus(view, "care_alerts", "open");
  const line = await waitFor(() => row(open));
  expect(line).toHaveTextContent("Water alert");
  expect(line).toHaveTextContent("Urgent");
  expect(line).toHaveTextContent("Open, not yet acknowledged");
  expect(line).toHaveTextContent("No notice is sent for these");
  expect(line).toHaveTextContent("Not closed yet");
  expect(row(byStatus(view, "care_alerts", "acknowledged"))).toHaveTextContent("Acknowledged by Bo");
  const fresh = byStatus(view, "owner_requests", "new");
  expect(row(fresh)).toHaveTextContent("Question");
  expect(row(fresh)).toHaveTextContent("New");
  expect(row(fresh)).toHaveTextContent("No response yet");
  expect(row(fresh)).toHaveTextContent("Not resolved yet");
  const working = byStatus(view, "owner_requests", "in_progress");
  expect(row(working)).toHaveTextContent(`Responded: in progress {${working.responded.at} America/Denver}`);
});

test("a staff note reads as a response without its words", async () => {
  const noted = byStatus(view, "owner_requests", "new");
  noted.responded = { at: "2026-01-02T10:00:00+00:00", how: "note" };
  show();
  const line = await waitFor(() => row(noted));
  expect(line).toHaveTextContent("Responded: staff note added {2026-01-02T10:00:00+00:00 America/Denver}");
  expect(line).toHaveTextContent("New");
  expect(line).not.toHaveTextContent(/no response yet/i);
});

test("every item opens where it lives", async () => {
  show();
  await screen.findByText("Manager Pulse");
  const linked = view.sources.flatMap((s) => s.items).filter((item) => item.link);
  expect(linked.length).toBeGreaterThan(3);
  for (const item of linked) {
    // Named for its horse and its time, so two "Water alert"s are told apart.
    const name = `Open ${item.title} for ${item.horses.join(", ")}, since {${item.since} America/Denver}`;
    expect(within(row(item)).getByRole("link", { name })).toHaveAttribute("href", item.link);
  }
  expect(within(screen.getByTestId("manager-pulse-source-missed_care")).getByRole("link", { name: "Open Missed Care" }))
    .toHaveAttribute("href", "/today");
});

test("Need help is said as it is, and nothing here turns it on", async () => {
  show();
  const part = await screen.findByTestId("manager-pulse-source-need_help");
  expect(part).toHaveTextContent("Need Help is off. Nothing here turns it on.");
  expect(within(part).queryByRole("link")).toBeNull();
  expect(within(part).queryByRole("button")).toBeNull();
});

test("Need help on links to it", async () => {
  Object.assign(source(view, "need_help"), { state: "on", link: "/care/help" });
  show();
  const part = await screen.findByTestId("manager-pulse-source-need_help");
  expect(part).toHaveTextContent("Need Help is on.");
  expect(part).not.toHaveTextContent("reaches nobody");
  expect(within(part).getByRole("link", { name: "Open Need Help" })).toHaveAttribute("href", "/care/help");
});

test("Need help on but reaching nobody says so", async () => {
  Object.assign(source(view, "need_help"), { state: "on", link: "/care/help", reaches_nobody: true });
  show();
  const part = await screen.findByTestId("manager-pulse-source-need_help");
  expect(part).toHaveTextContent("Need Help is on, but it reaches nobody: none of its recipients can take a request now.");
});

test("an empty source and a cut-off one say so", async () => {
  source(view, "care_alerts").items = [];
  source(view, "owner_requests").more = true;
  show();
  expect(await screen.findByTestId("manager-pulse-source-care_alerts")).toHaveTextContent("Nothing open.");
  const cut = screen.getByTestId("manager-pulse-source-owner_requests");
  expect(cut).toHaveTextContent("More than are shown here.");
  // Owner requests have no one page to open, so the card doesn't offer one.
  expect(cut).not.toHaveTextContent(/to see them all/);
});

test("a cut-off missed-care list doesn't promise Today shows the rest", async () => {
  // Today lists unacknowledged misses only, so the acknowledged ones with work still open aren't there to see.
  source(view, "missed_care").more = true;
  show();
  const cut = await screen.findByTestId("manager-pulse-source-missed_care");
  expect(cut).toHaveTextContent("More than are shown here.");
  expect(cut).not.toHaveTextContent(/to see them all/);
});

test("a miss whose task is gone says so", async () => {
  const missed = byStatus(view, "missed_care", "missed");
  missed.work = "missing";
  show();
  expect(await waitFor(() => row(missed))).toHaveTextContent("Its task no longer exists");
});

// The lead (#1701 comment 7667143793): nothing is drawn until there is an answer to show, as ScheduleConflictsCard does
// while it loads. Today mounts the card only once its own read says the pulse is on.
test("nothing is drawn before the first answer", async () => {
  let answer;
  api.get.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(container).toBeEmptyDOMElement();
  await act(async () => { answer({ data: view }); });
  expect(screen.getByTestId("manager-pulse")).toHaveTextContent("Missed Care");
});

test("a Retry after a failed first read says it is checking, in the card that said it failed", async () => {
  let answer;
  api.get.mockImplementationOnce(() => Promise.reject({ response: { status: 503 } }))
    .mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("The manager pulse couldn't be loaded.");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(within(screen.getByTestId("manager-pulse")).getByRole("status")).toHaveTextContent("Checking…");
  await act(async () => { answer({ data: view }); });
  expect(screen.getByTestId("manager-pulse")).toHaveTextContent("Missed Care");
});

test.each([404, 403])("an answer of %i (switched off, or not for this reader) shows nothing", async (status) => {
  api.get.mockImplementation(() => Promise.reject({ response: { status } }));
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  // Nothing is drawn before the first answer either, so the answer is let land before anything is checked.
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  expect(container).toBeEmptyDOMElement();
});

test("without the barn's zone yet, its times are on the viewer's clock, never a made-up zone", async () => {
  render(<MemoryRouter><ManagerPulse /></MemoryRouter>);
  const part = await screen.findByTestId("manager-pulse-source-missed_care");
  expect(part).toHaveTextContent(`As of {${source(view, "missed_care").as_of} undefined}`);
});

test("a 401 says to sign in again", async () => {
  api.get.mockImplementation(() => Promise.reject({ response: { status: 401 } }));
  show();
  expect(await screen.findByTestId("manager-pulse-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText("Missed Care")).toBeNull();
});

test("a failed read says so, and Retry reads again", async () => {
  api.get.mockImplementationOnce(() => Promise.reject({ response: { status: 500 } }));
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("The manager pulse couldn't be loaded.");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Missed Care")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("an answer that isn't the pulse is a failed read, never an empty card", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: { barn_id: "barn_pulse" } }));
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("The manager pulse couldn't be loaded.");
});

test.each([
  ["role", { id: "mgr", role: "barn_owner", barn_id: "barn_pulse" }],
  ["account", { id: "mgr2", role: "barn_manager", barn_id: "barn_pulse" }],
  ["barn", { id: "mgr", role: "barn_manager", barn_id: "barn_elsewhere" }],
])("a change of %s without a reload clears what was read and reads nothing more", async (_what, next) => {
  const { rerender } = show();
  const request = byStatus(view, "owner_requests", "in_progress");
  await waitFor(() => row(request));
  useAuth.mockReturnValue({ user: next });
  rerender(<MemoryRouter><ManagerPulse timezone="America/Denver" /></MemoryRouter>);
  // Today seals itself on the same change (useOperationalContext); the pulse does too, until the page is opened again.
  await waitFor(() => expect(screen.queryByTestId("manager-pulse")).toBeNull());
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("an answer that comes back after the role changed is never shown", async () => {
  let answer;
  api.get.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  const { rerender } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  useAuth.mockReturnValue({ user: { id: "mgr", role: "barn_owner", barn_id: "barn_pulse" } });
  rerender(<MemoryRouter><ManagerPulse timezone="America/Denver" /></MemoryRouter>);
  // The answer lands, and React draws whatever it leads to, before anything is checked.
  await act(async () => { answer({ data: view }); await new Promise((r) => setTimeout(r, 20)); });
  expect(screen.queryByTestId("manager-pulse")).toBeNull();
  expect(screen.queryByTestId(`manager-pulse-source-owner_requests`)).toBeNull();
});

test("someone made barn management without a reload is not read for until the page is opened again", async () => {
  useAuth.mockReturnValue({ user: { id: "mgr", role: "trainer", barn_id: "barn_pulse" } });
  const { rerender } = show();
  useAuth.mockReturnValue({ user: { id: "mgr", role: "barn_manager", barn_id: "barn_pulse" } });
  rerender(<MemoryRouter><ManagerPulse timezone="America/Denver" /></MemoryRouter>);
  await new Promise((r) => setTimeout(r, 0));
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId("manager-pulse")).toBeNull();
});

test.each(["trainer", "groom", "horse_owner"])("a %s is never asked", (role) => {
  useAuth.mockReturnValue({ user: { id: "x", role } });
  const { container } = show();
  expect(api.get).not.toHaveBeenCalled();
  expect(container).toBeEmptyDOMElement();
});

test("no text uses the colours that fail contrast", async () => {
  const { container } = show();
  await screen.findByText("Missed Care");
  expect(container.innerHTML).not.toMatch(/equine-platinum|inkSoft/);
});

// --- read again (the lead, #1701 comment 7667143793): a loaded pulse was never read again until the page was reloaded

// The card's clock: each focus comes `after` ms later (past the 30 s between reads on focus, unless a test says less).
let clock = 1700000000000;
beforeEach(() => { jest.spyOn(Date, "now").mockImplementation(() => clock); });
const focus = ({ after = 31000 } = {}) => act(async () => { clock += after; window.dispatchEvent(new Event("focus")); });
const visibility = (state, { after = 31000 } = {}) => act(async () => {
  clock += after;
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  document.dispatchEvent(new Event("visibilitychange"));
});
afterEach(() => { delete document.visibilityState; jest.restoreAllMocks(); });

test("it reads again when the window regains focus, and shows what it reads", async () => {
  show();
  const missed = byStatus(view, "missed_care", "missed");
  await waitFor(() => row(missed));
  const after = clone(served);
  source(after, "missed_care").items = source(after, "missed_care").items.filter((i) => i.id !== missed.id);
  api.get.mockImplementation(() => Promise.resolve({ data: after }));
  await focus();
  await waitFor(() => expect(screen.queryByTestId(`manager-pulse-item-${missed.id}`)).toBeNull());
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.get).toHaveBeenLastCalledWith("/manager-pulse",
    expect.objectContaining({ timeout: 15000, _expectedUser: "mgr", _expectedBarn: "barn_pulse" }));
});

test("it reads again when the page is shown again, never while it is hidden", async () => {
  show();
  await screen.findByText("Manager Pulse");
  await visibility("hidden");
  expect(api.get).toHaveBeenCalledTimes(1);
  await visibility("visible");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a focus while a read is out sends nothing more", async () => {
  show();
  await screen.findByText("Manager Pulse");
  let finish;
  api.get.mockImplementation(() => new Promise((resolve) => { finish = () => resolve({ data: view }); }));
  await focus();
  await focus();
  await visibility("visible");
  expect(api.get).toHaveBeenCalledTimes(2);
  await act(async () => { finish(); });
  await focus();
  expect(api.get).toHaveBeenCalledTimes(3);
});

test("it reads again when the care list changes, even with a read still out", async () => {
  const at = (careVersion) => <MemoryRouter><ManagerPulse timezone="America/Denver" careVersion={careVersion} /></MemoryRouter>;
  const { rerender } = render(at(0));
  await screen.findByText("Manager Pulse");
  expect(api.get).toHaveBeenCalledTimes(1);
  // A read sent before a miss was acknowledged may not see it: the change asks again, and only the later answer counts.
  let finishEarlier;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { finishEarlier = () => resolve({ data: view }); }));
  await focus();
  const missed = byStatus(view, "missed_care", "missed");
  const after = clone(served);
  source(after, "missed_care").items = source(after, "missed_care").items.filter((i) => i.id !== missed.id);
  api.get.mockImplementation(() => Promise.resolve({ data: after }));
  rerender(at(1));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(screen.queryByTestId(`manager-pulse-item-${missed.id}`)).toBeNull());
  await act(async () => { finishEarlier(); });
  expect(screen.queryByTestId(`manager-pulse-item-${missed.id}`)).toBeNull();
});

test("a read again that fails keeps what was shown and says so, with Retry", async () => {
  show();
  const missed = byStatus(view, "missed_care", "missed");
  await waitFor(() => row(missed));
  api.get.mockImplementation(() => Promise.reject({ response: { status: 500 } }));
  await focus();
  expect(await screen.findByRole("alert")).toHaveTextContent("The manager pulse couldn't be loaded.");
  expect(row(missed)).toBeInTheDocument();
});

test.each([404, 403])("a read again answered %i hides the card", async (status) => {
  const { container } = show();
  await screen.findByText("Manager Pulse");
  api.get.mockImplementation(() => Promise.reject({ response: { status } }));
  await focus();
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("once hidden, a focus reads nothing more", async () => {
  api.get.mockImplementation(() => Promise.reject({ response: { status: 404 } }));
  show();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await focus();
  await visibility("visible");
  expect(api.get).toHaveBeenCalledTimes(1);
});

// --- a horse no longer in this barn: its alerts and requests can't be opened here, so they are left out and counted

test("care alerts and owner requests say how many were left out for horses no longer in this barn, and why", async () => {
  source(view, "care_alerts").not_in_barn = 1;
  source(view, "owner_requests").not_in_barn = 3;
  show();
  const alerts = await screen.findByTestId("manager-pulse-source-care_alerts");
  expect(alerts).toHaveTextContent(
    "1 for a horse no longer in this barn isn't shown here: it can't be opened from this barn.");
  expect(screen.getByTestId("manager-pulse-source-owner_requests")).toHaveTextContent(
    "3 for horses no longer in this barn aren't shown here: they can't be opened from this barn.");
});

test("with none left out, nothing is said of horses no longer in this barn", async () => {
  show();
  await screen.findByText("Manager Pulse");
  expect(source(view, "care_alerts").not_in_barn).toBe(0);
  expect(screen.queryByText(/no longer in this barn/)).toBeNull();
});


// --- the follow-up (the lead, #1985 comment 7694478560) --------------------------------------------------------------

test("a focus within 30 seconds of the last read reads nothing; one after it reads again", async () => {
  show();
  await screen.findByText("Manager Pulse");
  await focus({ after: 29000 });
  await visibility("visible", { after: 500 });
  expect(api.get).toHaveBeenCalledTimes(1);
  await focus({ after: 1000 });   // 30.5 s after the first read
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await focus({ after: 1000 });   // 1 s after that one
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("a change in Care's list reads at once, however soon after the last read", async () => {
  const at = (careVersion) => <MemoryRouter><ManagerPulse timezone="America/Denver" careVersion={careVersion} /></MemoryRouter>;
  const { rerender } = render(at(0));
  await screen.findByText("Manager Pulse");
  rerender(at(1));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("with nothing listed but some left out, the source says only what was left out", async () => {
  source(view, "care_alerts").items = [];
  source(view, "care_alerts").not_in_barn = 2;
  source(view, "owner_requests").items = [];
  show();
  const alerts = await screen.findByTestId("manager-pulse-source-care_alerts");
  expect(alerts).not.toHaveTextContent("Nothing open.");
  expect(alerts).toHaveTextContent("2 for horses no longer in this barn aren't shown here: they can't be opened from this barn.");
  // Nothing listed and nothing left out still says so.
  expect(screen.getByTestId("manager-pulse-source-owner_requests")).toHaveTextContent("Nothing open.");
});
