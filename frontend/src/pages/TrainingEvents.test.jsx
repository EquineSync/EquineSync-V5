import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { TrainingEventsList, TrainingEventDetail, clearPrivateEventWork } from "./TrainingEvents";
import { withTrainingEvents, TRAINING_EVENTS_ITEM } from "../components/Sidebar";
import { api } from "../lib/api";
import { resetTrainingEventsAvailable } from "../lib/trainingEventsCapability";

let mockUser = { id: "trainer-1", role: "trainer", barn_id: "barn-b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: (v) => String(v) }));

const division = (extra = {}) => ({ id: "div_a", name: "Cross rails", capacity: 2, waitlist: true, entered: 1, waitlisted: 1, ...extra });
const entry = (extra = {}) => ({
  id: "tee_1", event_id: "tev_1", division_id: "div_a", rider_id: "r1", horse_id: "h1", rider_name: "Ada Rider", horse_name: "Horse 1",
  state: "entered", version: 2, waitlist_position: null, confirmation: { state: "not_recorded" }, ...extra,
});
const event = (extra = {}) => ({
  id: "tev_1", version: 3, status: "open", title: "Autumn Classic", start_date: "2026-11-14", end_date: "2026-11-15",
  location: "Show grounds", roster_visibility: "count_only", divisions: [division()], entered_total: 1, can_manage: true,
  entries: [entry(), entry({ id: "tee_2", rider_id: "r2", rider_name: "Bea Rider", state: "waitlisted", waitlist_position: 1 })],
  ...extra,
});

function Where() {
  const location = useLocation();
  return <div data-testid="where">{location.pathname}</div>;
}

const renderAt = (path) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/training-events" element={<><TrainingEventsList /><Where /></>} />
      <Route path="/training-events/:eventId" element={<><TrainingEventDetail /><Where /></>} />
    </Routes>
  </MemoryRouter>,
);

const PREVIEW = { preview_version: "pv1", families: 2, show_office_to_contact: 1, places_freed: 1, waitlist: [],
  affected: [{ entry_id: "tee_1", rider_name: "Ada Rider", horse_name: "Horse 1", state: "entered", division: "Cross rails" },
             { entry_id: "tee_2", rider_name: "Bea Rider", horse_name: null, state: "waitlisted", division: "Cross rails" }],
  downstream: { transport: "not_recorded_in_equinesync", refunds: "never_automatic", notices: "not_sent" } };

function serve({ available = true, events = [event()], detail = event(), templates = [] } = {}) {
  api.get.mockImplementation((url) => {
    if (url === "/training-events/capabilities") return Promise.resolve({ data: { available } });
    if (url === "/training-events") return Promise.resolve({ data: { items: events } });
    if (url === "/training-event-templates") return Promise.resolve({ data: { items: templates } });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r3", full_name: "Cy Rider" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h3", name: "Horse 3" }] });
    if (url.endsWith("/documents")) return Promise.resolve({ data: { requirements: [], entries: [], can_review: false } });
    if (url.endsWith("/withdrawal-preview")) return Promise.resolve({ data: PREVIEW });
    if (url.startsWith("/training-events/")) return Promise.resolve({ data: detail });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  resetTrainingEventsAvailable();
  clearPrivateEventWork();
  mockUser = { id: "trainer-1", role: "trainer", barn_id: "barn-b" };
});

test("switched off shows the notice and asks for nothing else", async () => {
  serve({ available: false });
  renderAt("/training-events");
  expect(await screen.findByText(/not switched on in this environment/)).toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/training-events/capabilities"]);
});

test("staff create a blank draft event with its divisions and open it", async () => {
  serve({ events: [] });
  api.post.mockResolvedValue({ data: event({ id: "tev_new", status: "draft" }) });
  renderAt("/training-events");
  fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Winter series" } });
  fireEvent.change(screen.getByLabelText("Division name"), { target: { value: "Open" } });
  fireEvent.change(screen.getByLabelText("Cap"), { target: { value: "4" } });
  fireEvent.click(screen.getByLabelText("Waitlist"));
  fireEvent.click(screen.getByText("Create Draft Event"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/training-events/tev_new"));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/training-events");
  expect(body).toMatchObject({ title: "Winter series", kind: "show", divisions: [{ name: "Open", capacity: 4, waitlist: true }] });
  expect(body.request_id).toMatch(/^[a-z0-9-]{6,}$/);
  expect(body.template_id).toBeUndefined();
});

test("starting from a template sends its id and version, not divisions", async () => {
  serve({ events: [], templates: [{ id: "tet_1", name: "Hunter show", version: 4 }] });
  api.post.mockResolvedValue({ data: event({ id: "tev_t" }) });
  renderAt("/training-events");
  fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Spring" } });
  fireEvent.change(screen.getByLabelText("Start from"), { target: { value: "tet_1" } });
  expect(await screen.findByText(/people, dates and notes are never copied/)).toBeInTheDocument();
  expect(screen.queryByLabelText("Division name")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Create Draft Event"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({ template_id: "tet_1", template_version: 4 });
  expect(api.post.mock.calls[0][1].divisions).toBeUndefined();
});

test("a lost response is retried with the same request id", async () => {
  serve({ events: [] });
  api.post.mockRejectedValueOnce({ message: "Network lost" }).mockResolvedValueOnce({ data: event({ id: "tev_r" }) });
  renderAt("/training-events");
  fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Retry show" } });
  fireEvent.click(screen.getByText("Create Draft Event"));
  expect(await screen.findByRole("alert")).toHaveTextContent("The event was not created.");
  fireEvent.click(screen.getByText("Create Draft Event"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("staff see every entry, act with the version they read, and see the server's result", async () => {
  serve();
  const admitted = event({ entries: [entry(), entry({ id: "tee_2", rider_id: "r2", rider_name: "Bea Rider", state: "entered", version: 3 })] });
  api.post.mockResolvedValueOnce({ data: admitted })
    .mockResolvedValueOnce({ data: event({ entries: [entry({ state: "withdrawn" }), admitted.entries[1]] }) });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText("Ada Rider on Horse 1")).toBeInTheDocument();
  expect(screen.getByText("Waitlisted #1")).toBeInTheDocument();
  expect(screen.getByText(/participants see counts only/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Admit Bea Rider on Horse 1" }));
  await waitFor(() => expect(screen.queryByText("Waitlisted #1")).not.toBeInTheDocument());
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/entries/tee_2/admit", expect.objectContaining({ version: 2 })]);
  const withdraw = screen.getByRole("button", { name: "Withdraw Ada Rider on Horse 1" });
  expect(withdraw).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Withdrawal reason for Ada Rider on Horse 1"), { target: { value: "Lame" } });
  fireEvent.click(withdraw);
  expect(await screen.findByText("Withdrawn")).toBeInTheDocument();
  expect(api.post.mock.calls[1]).toEqual(["/training-events/tev_1/entries/tee_1/withdraw", expect.objectContaining({ version: 2, reason: "Lame" })]);
  expect(screen.getByText(/admits nobody automatically/)).toBeInTheDocument();
});

test("recording the show office's answer is per entry", async () => {
  serve();
  api.post.mockResolvedValue({ data: event({ entries: [entry({ confirmation: { state: "confirmed" } })] }) });
  renderAt("/training-events/tev_1");
  fireEvent.click(await screen.findByRole("button", { name: "Record show office confirmed for Ada Rider on Horse 1" }));
  expect(await screen.findByText(/Show office: confirmed/)).toBeInTheDocument();
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/entries/tee_1/confirmation", expect.objectContaining({ state: "confirmed", version: 2 })]);
});

test("a refused change shows the server's reason, reloads, and a corrected retry is a new change", async () => {
  serve();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "waitlist_order", message: "Admit the first entry on the waitlist before later ones." } } } });
  renderAt("/training-events/tev_1");
  await screen.findByText("Ada Rider on Horse 1");
  const gets = () => api.get.mock.calls.filter(([url]) => url === "/training-events/tev_1").length;
  const before = gets();
  fireEvent.click(screen.getByRole("button", { name: "Admit Bea Rider on Horse 1" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Admit the first entry on the waitlist");
  await waitFor(() => expect(gets()).toBe(before + 1));
  fireEvent.click(screen.getByRole("button", { name: "Admit Bea Rider on Horse 1" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("cancelling shows the impact first and confirms exactly that preview", async () => {
  serve();
  api.post.mockResolvedValue({ data: event({ status: "cancelled", entries: [] }) });
  renderAt("/training-events/tev_1");
  fireEvent.click(await screen.findByText("Cancel Event"));
  expect(await screen.findByText(/2 entries will be withdrawn \(2 families\)/)).toBeInTheDocument();
  expect(screen.getByText(/Tell the show office about 1 confirmed entry/)).toBeInTheDocument();
  expect(screen.getByText(/refunds: never automatic/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  const confirm = screen.getByText("Cancel and Withdraw These Entries");
  expect(confirm).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Organiser cancelled" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/cancel", expect.objectContaining({ preview_version: "pv1", reason: "Organiser cancelled" })]);
  expect(await screen.findByText(/^cancelled/)).toBeInTheDocument();
});

test("a refused oversized cancellation preview offers no completion action", async () => {
  serve();
  const get = api.get.getMockImplementation();
  const path = "/training-events/tev_1/withdrawal-preview";
  const previewRefusal = jest.fn().mockRejectedValue({
    response: { status: 409, data: { detail: "This event has more than 5,000 active entries." } },
  });
  api.get.mockImplementation((url, config) => url === path ? previewRefusal() : get(url, config));
  renderAt("/training-events/tev_1");
  const review = await screen.findByRole("button", { name: "Cancel Event" });
  await act(async () => { fireEvent.click(review); });
  expect(previewRefusal).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls.map(([url]) => url)).toContain(path);
  expect(screen.queryByRole("button", { name: "Cancel and Withdraw These Entries" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Cancel Event" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("while the server has not answered, the page does not claim the feature is off", async () => {
  let answer;
  api.get.mockImplementation((url) => (url === "/training-events/capabilities"
    ? new Promise((resolve) => { answer = resolve; }) : Promise.resolve({ data: { items: [] } })));
  renderAt("/training-events");
  expect(await screen.findByText(/Checking whether training events are available/)).toBeInTheDocument();
  expect(screen.queryByText(/not switched on/)).not.toBeInTheDocument();
  answer({ data: { available: false } });
  expect(await screen.findByText(/not switched on in this environment/)).toBeInTheDocument();
});

test("a staff member the server does not let manage this event sees no controls and no crash", async () => {
  serve({ detail: { ...event({ can_manage: false }), entries: undefined, my_entries: undefined, roster: null } });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText(/None of your riders are on this event/)).toBeInTheDocument();
  expect(screen.queryByText("Cancel Event")).not.toBeInTheDocument();
});

test("staff add a pair to a division as interest or entry", async () => {
  serve();
  api.post.mockResolvedValue({ data: event() });
  renderAt("/training-events/tev_1");
  const rider = await screen.findByLabelText("Rider");
  await screen.findByText("Cy Rider");
  fireEvent.change(rider, { target: { value: "r3" } });
  fireEvent.change(screen.getByLabelText("Record as"), { target: { value: "interest" } });
  fireEvent.click(screen.getByText("Save Entry"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/entries", expect.objectContaining({
    rider_id: "r3", horse_id: null, division_id: "div_a", intent: "interest" })]);
});

test("participants see counts and their own entries, never other names unless released", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  serve({ detail: { ...event({ can_manage: false }), entries: undefined, roster: null,
    my_entries: [entry({ state: "waitlisted", waitlist_position: 2, confirmation: { state: "not_recorded" } })] } });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText(/Ada Rider on Horse 1 — Waitlisted/)).toBeInTheDocument();
  expect(screen.getByText(/has not released the names/)).toBeInTheDocument();
  expect(screen.queryByText("Bea Rider")).not.toBeInTheDocument();
  expect(screen.queryByText("Admit")).not.toBeInTheDocument();
  expect(screen.queryByText("Create Draft Event")).not.toBeInTheDocument();
  const row = screen.getByRole("row", { name: /Cross rails/ });
  expect(Array.from(row.querySelectorAll("td")).map((cell) => cell.textContent)).toEqual(["Cross rails", "1", "2", "1 waiting"]);
});

test("a released roster lists only what the server sent", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  serve({ detail: { ...event({ can_manage: false, roster_visibility: "names_released" }), entries: undefined, my_entries: [],
    roster: [{ division_id: "div_a", rider_name: "Bea Rider", horse_name: "Horse 2" }] } });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText("Bea Rider on Horse 2")).toBeInTheDocument();
  expect(screen.getByText(/None of your riders are on this event/)).toBeInTheDocument();
});

test("the sidebar shows Training events only when switched on", () => {
  const sections = [{ label: "Account", items: [] }, { label: "Trainer", items: [{ to: "/lessons" }] }];
  expect(withTrainingEvents(sections, false)).toBe(sections);
  const shown = withTrainingEvents(sections, true);
  expect(shown[1].items).toEqual([{ to: "/lessons" }, TRAINING_EVENTS_ITEM]);
  expect(shown[0].items).toEqual([]);
  expect(withTrainingEvents([{ label: "Rider", items: [] }], true)[0].items).toEqual([TRAINING_EVENTS_ITEM]);
});

test("staff admit only guardian-approved requests and see withdrawn guardian authority", async () => {
  serve({ detail: event({ entries: [
    entry({ id: "tee_req", rider_name: "Tia Teen", state: "requested" }),
    entry({ id: "tee_ok", rider_name: "Kit Kid", state: "awaiting_trainer" }),
    entry({ id: "tee_lost", rider_name: "Lou Minor", state: "entered", guardian_authority_current: false }),
  ] }) });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText("Waiting for guardian")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Admit Tia Teen on Horse 1" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Admit Kit Kid on Horse 1" })).toBeInTheDocument();
  expect(screen.getByText(/guardian authority or event consent has been withdrawn/)).toHaveAttribute("role", "status");
});

test("a participant asks to enter; the request holds no place and names no horse unless chosen", async () => {
  mockUser = { id: "teen-1", role: "rider", barn_id: "barn-b" };
  serve({ detail: { ...event({ can_manage: false }), entries: undefined, my_entries: [], roster: null } });
  api.post.mockResolvedValue({ data: { ...event({ can_manage: false }), entries: undefined, roster: null,
    my_entries: [entry({ id: "tee_new", rider_name: "Cy Rider", state: "requested" })] } });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText(/A request holds no place/)).toBeInTheDocument();
  await screen.findByText("Cy Rider");
  fireEvent.change(screen.getByLabelText("Rider"), { target: { value: "r3" } });
  fireEvent.click(screen.getByText("Send Request"));
  expect(await screen.findByText(/Cy Rider on Horse 1 — Waiting for guardian/)).toBeInTheDocument();
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/entry-requests",
    expect.objectContaining({ rider_id: "r3", horse_id: null, division_id: "div_a" })]);
  expect(screen.queryByRole("button", { name: /Approve request/ })).not.toBeInTheDocument();  // a teen never reviews
});

test("a guardian approves a request, moving it to another division, or declines it", async () => {
  mockUser = { id: "parent-1", role: "parent", barn_id: "barn-b" };
  const divisions = [division(), division({ id: "div_b", name: "Long stirrup" })];
  const waiting = entry({ id: "tee_w", rider_name: "Tia Teen", state: "requested", version: 4, can_review: true });
  serve({ detail: { ...event({ can_manage: false, divisions }), entries: undefined, roster: null, my_entries: [waiting] } });
  api.post.mockResolvedValue({ data: { ...event({ can_manage: false, divisions }), entries: undefined, roster: null,
    my_entries: [{ ...waiting, state: "awaiting_trainer", division_id: "div_b", version: 5, can_review: false }] } });
  renderAt("/training-events/tev_1");
  fireEvent.change(await screen.findByLabelText("Division for Tia Teen on Horse 1"), { target: { value: "div_b" } });
  fireEvent.click(screen.getByRole("button", { name: "Approve request for Tia Teen on Horse 1" }));
  expect(await screen.findByText(/Tia Teen on Horse 1 — Waiting for trainer/)).toBeInTheDocument();
  expect(api.post.mock.calls[0]).toEqual(["/training-events/tev_1/entries/tee_w/guardian-review",
    expect.objectContaining({ decision: "approve", division_id: "div_b", version: 4 })]);
  expect(screen.queryByRole("button", { name: /Decline request/ })).not.toBeInTheDocument();
});

test("a guardian's decline sends no division", async () => {
  mockUser = { id: "parent-1", role: "parent", barn_id: "barn-b" };
  const waiting = entry({ id: "tee_d", rider_name: "Tia Teen", state: "requested", version: 2, can_review: true });
  serve({ detail: { ...event({ can_manage: false }), entries: undefined, roster: null, my_entries: [waiting] } });
  api.post.mockResolvedValue({ data: { ...event({ can_manage: false }), entries: undefined, roster: null, my_entries: [] } });
  renderAt("/training-events/tev_1");
  fireEvent.click(await screen.findByRole("button", { name: "Decline request for Tia Teen on Horse 1" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({ decision: "decline", version: 2 });
  expect(api.post.mock.calls[0][1].division_id).toBeUndefined();
});

// FF-17-R009: the server says who may review a waiting request (can_review), so the login's role decides nothing here.
const teensRequest = (extra) => entry({ id: "tee_g", rider_name: "Tia Teen", state: "requested", version: 3, ...extra });
const familyPage = (my_entries) => serve({ detail: { ...event({ can_manage: false }), entries: undefined, roster: null, my_entries } });
const reviewButtons = () => screen.queryAllByRole("button", { name: /^(Approve|Decline) request for / }).map((b) => b.getAttribute("aria-label"));

test.each(["horse_owner", "rider", "parent"])("FF-17-R009 a guardian whose login is %s reviews the request the server says they may", async (role) => {
  mockUser = { id: "guardian-1", role, barn_id: "barn-b" };
  familyPage([teensRequest({ can_review: true }), teensRequest({ id: "tee_h", rider_name: "Kit Kid", can_review: false })]);
  renderAt("/training-events/tev_1");
  await screen.findByText(/Tia Teen on Horse 1 — Waiting for guardian/);
  expect(reviewButtons()).toEqual(["Approve request for Tia Teen on Horse 1", "Decline request for Tia Teen on Horse 1"]);
});

test.each([["says no", { can_review: false }], ["doesn't say", {}]])("FF-17-R009 a parent login gets no buttons on a waiting request when the server %s", async (_, flag) => {
  mockUser = { id: "parent-1", role: "parent", barn_id: "barn-b" };
  familyPage([teensRequest(flag)]);
  renderAt("/training-events/tev_1");
  await screen.findByText(/Tia Teen on Horse 1 — Waiting for guardian/);
  expect(reviewButtons()).toEqual([]);
});

test("FF-17-R009 staff who are the rider's guardian review from the trainer's page, and only that request", async () => {
  const divisions = [division(), division({ id: "div_b", name: "Long stirrup" })];
  const theirs = teensRequest({ can_review: true });
  serve({ detail: event({ divisions, entries: [theirs, teensRequest({ id: "tee_h", rider_name: "Kit Kid", can_review: false })] }) });
  api.post.mockResolvedValue({ data: event({ divisions, entries: [{ ...theirs, state: "awaiting_trainer", version: 4, can_review: false }] }) });
  renderAt("/training-events/tev_1");
  await screen.findByTestId("entry-tee_g");
  expect(reviewButtons()).toEqual(["Approve request for Tia Teen on Horse 1", "Decline request for Tia Teen on Horse 1"]);
  fireEvent.change(screen.getByLabelText("Division for Tia Teen on Horse 1"), { target: { value: "div_b" } });
  fireEvent.click(screen.getByRole("button", { name: "Approve request for Tia Teen on Horse 1" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Admit Tia Teen on Horse 1" })).not.toBeNull());
  expect(api.post.mock.calls).toEqual([["/training-events/tev_1/entries/tee_g/guardian-review",
    expect.objectContaining({ decision: "approve", division_id: "div_b", version: 3 })]]);
  expect(reviewButtons()).toEqual([]);
});

test("FF-17-R009 on the trainer's page a refused review re-reads the request's current division", async () => {
  const divisions = [division(), division({ id: "div_b", name: "Long stirrup" })];
  serve({ detail: event({ divisions, entries: [teensRequest({ can_review: true })] }) });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "entry_changed", message: "This entry changed." } } } });
  renderAt("/training-events/tev_1");
  const approve = await screen.findByRole("button", { name: "Approve request for Tia Teen on Horse 1" });
  expect(screen.getByLabelText("Division for Tia Teen on Horse 1")).toHaveValue("div_a");
  serve({ detail: event({ divisions, entries: [teensRequest({ can_review: true, division_id: "div_b", version: 4 })] }) });
  fireEvent.click(approve);
  expect(await screen.findByRole("alert")).toHaveTextContent("This entry changed.");
  await waitFor(() => expect(screen.getByLabelText("Division for Tia Teen on Horse 1")).toHaveValue("div_b"));
});

test("rider logins find Training events in the Rider section", () => {
  const shown = withTrainingEvents([{ label: "Account", items: [] }, { label: "Rider", items: [{ to: "/my-lessons" }] }], true);
  expect(shown[1].items).toEqual([{ to: "/my-lessons" }, TRAINING_EVENTS_ITEM]);
  expect(shown[0].items).toEqual([]);
});

test("families are offered only their own horses", async () => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-b" };
  serve({ detail: { ...event({ can_manage: false }), entries: undefined, my_entries: [], roster: null } });
  api.get.mockImplementation((url) => {
    if (url === "/training-events/capabilities") return Promise.resolve({ data: { available: true } });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Ada Rider" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h_mine", name: "My Mare", owner_id: "owner-1" },
                                                           { id: "h_theirs", name: "Their Gelding", owner_id: "someone" }] });
    return Promise.resolve({ data: { ...event({ can_manage: false }), entries: undefined, my_entries: [], roster: null } });
  });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText("My Mare")).toBeInTheDocument();
  expect(screen.queryByText("Their Gelding")).not.toBeInTheDocument();
});

test.each(["barn_owner", "veterinarian"])("a %s asks to enter only the riders they act for", async (role) => {
  // The barn's rider list is a barn owner's whole barn and empty for a provider, so neither is what they may ask for.
  mockUser = { id: "keeper-1", role, barn_id: "barn-b" };
  serve({ detail: { ...event({ can_manage: false }), entries: undefined, my_entries: [], roster: null } });
  const others = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === "/training-events/capabilities"
    ? Promise.resolve({ data: { available: true, acts_for: [{ id: "r-tia", full_name: "Tia Teen" }] } }) : others(url)));
  api.post.mockResolvedValue({ data: { ...event({ can_manage: false }), entries: undefined, roster: null, my_entries: [] } });
  renderAt("/training-events/tev_1");
  const riders = await screen.findByLabelText("Rider");
  expect([...riders.options].map((option) => option.textContent)).toEqual(["Choose a rider", "Tia Teen"]);
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/riders");
  fireEvent.change(riders, { target: { value: "r-tia" } });
  fireEvent.click(screen.getByText("Send Request"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/training-events/tev_1/entry-requests",
    expect.objectContaining({ rider_id: "r-tia", horse_id: null, division_id: "div_a" })));
});

test("a guardian sees no controls on a request that is no longer waiting for them, and no form on a closed event", async () => {
  mockUser = { id: "parent-1", role: "parent", barn_id: "barn-b" };
  serve({ detail: { ...event({ can_manage: false, status: "closed" }), entries: undefined, roster: null,
    my_entries: [entry({ id: "tee_a", rider_name: "Tia Teen", state: "awaiting_trainer", can_review: false })] } });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText(/Tia Teen on Horse 1 — Waiting for trainer/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Approve request/ })).not.toBeInTheDocument();
  expect(screen.queryByText("Send Request")).not.toBeInTheDocument();
});

test("a refused review reloads and the row re-reads the current division and version", async () => {
  mockUser = { id: "parent-1", role: "parent", barn_id: "barn-b" };
  const divisions = [division(), division({ id: "div_b", name: "Long stirrup" })];
  const first = entry({ id: "tee_r", rider_name: "Tia Teen", state: "requested", version: 1, can_review: true });
  const moved = { ...first, division_id: "div_b", version: 2 };
  let detailCalls = 0;
  api.get.mockImplementation((url) => {
    if (url === "/training-events/capabilities") return Promise.resolve({ data: { available: true } });
    if (url === "/riders" || url === "/horses") return Promise.resolve({ data: [] });
    detailCalls += 1;
    return Promise.resolve({ data: { ...event({ can_manage: false, divisions }), entries: undefined, roster: null,
      my_entries: [detailCalls === 1 ? first : moved] } });
  });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "entry_changed", message: "This entry changed." } } } })
    .mockResolvedValueOnce({ data: { ...event({ can_manage: false, divisions }), entries: undefined, roster: null, my_entries: [] } });
  renderAt("/training-events/tev_1");
  fireEvent.click(await screen.findByRole("button", { name: "Approve request for Tia Teen on Horse 1" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This entry changed.");
  await waitFor(() => expect(screen.getByLabelText("Division for Tia Teen on Horse 1")).toHaveValue("div_b"));
  fireEvent.click(screen.getByRole("button", { name: "Approve request for Tia Teen on Horse 1" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toMatchObject({ version: 2, decision: "approve" });
  expect(api.post.mock.calls[1][1].division_id).toBeUndefined();
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("an entry shows its ride time with the source version", async () => {
  serve({ detail: event({ entries: [entry({ ride_time: { at: "2026-11-14T09:10", ring: "Ring 1", source_version: "Prize list v2" } })] }) });
  renderAt("/training-events/tev_1");
  expect(await screen.findByText(/rides 2026-11-14 09:10 Ring 1 \(Prize list v2\)/)).toBeInTheDocument();
});

test("an event detail shows loading until its read answers", async () => {
  serve();
  let answer;
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === "/training-events/tev_1" ? new Promise((resolve) => { answer = resolve; }) : base(url)));
  renderAt("/training-events/tev_1");
  expect(await screen.findByTestId("event-loading")).toBeInTheDocument();
  answer({ data: event() });
  expect(await screen.findByText("Autumn Classic")).toBeInTheDocument();
  expect(screen.queryByTestId("event-loading")).not.toBeInTheDocument();
});

test("an expired event link (404) says it is not available, with the way back to Training events", async () => {
  serve();
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === "/training-events/tev_gone"
    ? Promise.reject({ response: { status: 404, data: { detail: "Not found" } } }) : base(url)));
  renderAt("/training-events/tev_gone");
  expect(await screen.findByTestId("event-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("event-retry")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Training Events/ })).toHaveAttribute("href", "/training-events");
});

test("an event read that fails on the network offers a retry that reads it again", async () => {
  serve();
  let calls = 0;
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => (url === "/training-events/tev_1" && ++calls === 1 ? Promise.reject(new Error("Network Error")) : base(url)));
  renderAt("/training-events/tev_1");
  expect(await screen.findByText("This event could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByTestId("event-unavailable")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("event-retry"));
  expect(await screen.findByText("Autumn Classic")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
