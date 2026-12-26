import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import MyLessons from "./MyLessons";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
const groups = "/my-lessons/group-lessons";
const first = { opening_id: "group-1", date: "2026-11-24", start_time: "2026-11-24T17:00:00Z",
  duration_min: 45, trainer_name: "Tess Temple", capacity: 2, places_left: 1,
  for_rider_ids: ["r-a", "r-b"], joined_rider_ids: [] };
const second = { ...first, date: "2026-12-01", start_time: "2026-12-01T17:00:00Z" };
const riders = [{ id: "r-a", name: "Ada Amberly" }, { id: "r-b", name: "Bea Birch" }];
const entry = { id: "wait-1", date: first.date, opening_id: first.opening_id, rider_id: "r-a", status: "waiting" };
const confirmedJoin = { lesson_id: "lesson-new", opening_id: first.opening_id, date: first.date, rider_id: "r-a" };
const booking = { ...confirmedJoin, trainer_name: "Tess T.", start_time: first.start_time, duration_min: 45 };
const reply = data => Promise.resolve({ data });
let dates, waits, participants, home;

beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: "parent", barn_id: "barn", role: "parent", minor_status: "adult" };
  home = { riders, lessons: [], allowances: [], barn_timezone: "America/Chicago", lesson_requests_available: true, group_lessons_available: true };
  dates = [first, second]; waits = [];
  participants = () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: true, booked_count: 2, booked: ["Cal C."] });
  api.get.mockImplementation((url, config) => {
    if (url === "/my-practice-photo-consents") return reply([]);
    if (url === "/my-lessons") return reply({ ...home });
    if (url === "/my-lessons/find-a-time") return reply({ times: [] });
    if (url === "/my-lessons/booking-requests") return reply({ requests: [] });
    if (url === groups) return reply({ dates });
    if (url === groups + "/waitlist") return reply({ entries: waits });
    if (url === groups + "/group-1/participants") return participants(config.params.date);
    throw Error("Unexpected read " + url);
  });
});
const view = () => <MemoryRouter><MyLessons /></MemoryRouter>;
async function open() {
  render(view());
  await userEvent.click(await screen.findByRole("button", { name: "Find a lesson time" }));
  await userEvent.click(await screen.findByRole("button", { name: "Find group lessons" }));
  const panel = within(screen.getByRole("region", { name: "Group lessons" }));
  await panel.findByLabelText("Rider");
  return panel;
}
async function choose(panel, rider = "r-a", index = 1) {
  await userEvent.selectOptions(panel.getByLabelText("Rider"), rider);
  const select = panel.getByLabelText("Group lesson date");
  await userEvent.selectOptions(select, select.options[index].value);
}
test("group lessons off leaves the ordinary schedule and makes no group requests", async () => {
  delete home.group_lessons_available;
  render(view());
  await screen.findByRole("heading", { name: "Ada Amberly" });
  expect(screen.queryByRole("button", { name: "Find group lessons" })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url.startsWith(groups))).toBe(false);
});
test("a guardian joins exactly one date for the selected rider and can reopen their schedule", async () => {
  const panel = await open();
  await choose(panel);
  expect(panel.queryByText(/Amberly|Birch|Temple/)).toBeNull();
  expect(panel.queryByRole("button", { name: "Show participants" })).toBeNull();
  api.post.mockImplementation(() => {
    dates = [{ ...first, for_rider_ids: ["r-b"], joined_rider_ids: ["r-a"], places_left: 0 }, second];
    home.group_bookings = [booking];
    return reply(confirmedJoin);
  });
  await userEvent.click(panel.getByRole("button", { name: "Join lesson" }));
  expect(await screen.findByText("Group lesson booked.")).toBeInTheDocument();
  expect(screen.getByText("Group lesson")).toBeInTheDocument();
  expect(screen.getByText("Trainer: Tess T.")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("heading", { name: "Ada Amberly" })).toHaveFocus());
  expect(api.post).toHaveBeenCalledWith(groups + "/join",
    { request_id: expect.any(String), rider_id: "r-a", opening_id: first.opening_id, date: first.date },
    { _expectedUser: "parent", _expectedBarn: "barn" });
  expect(api.get.mock.calls.some(([url]) => url.endsWith("/participants"))).toBe(false);
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/my-lessons")).toHaveLength(2));
});

test("future eligibility is read-only for the selected rider, independent of a sibling's booking", async () => {
  dates = [{ ...first, joined_rider_ids: ["r-b"], for_rider_ids: [], joining_from: { "r-a": "2026-12-03" } }];
  const panel = await open();
  await choose(panel);
  expect(panel.getByText("You can join from 2026-12-03.")).toBeInTheDocument();
  expect(panel.queryByRole("button", { name: /^Join/ })).toBeNull();
  expect(panel.queryByRole("button", { name: "Show participants" })).toBeNull();
  await choose(panel, "r-b");
  expect(panel.getByText("Booked")).toBeInTheDocument();
  await userEvent.click(panel.getByRole("button", { name: "View my schedule" }));
  expect(api.post).not.toHaveBeenCalled();
});

test("full dates allow joining and leaving one waitlist; the other week and sibling stay separate", async () => {
  dates = [{ ...first, places_left: 0 }, second];
  const panel = await open();
  await choose(panel);
  expect(panel.getByText(/more than two hours/)).toBeInTheDocument();
  api.post.mockImplementationOnce(() => { waits = [entry]; return reply(entry); });
  await userEvent.click(panel.getByRole("button", { name: "Join waitlist" }));
  expect(await panel.findByText("On the waitlist")).toBeInTheDocument();
  expect(api.post.mock.calls[0]).toEqual([groups + "/waitlist", { request_id: expect.any(String),
    opening_id: first.opening_id, date: first.date, rider_id: "r-a" }, { _expectedUser: "parent", _expectedBarn: "barn" }]);
  expect(panel.queryByRole("button", { name: "Show participants" })).toBeNull();
  await choose(panel, "r-b");
  expect(panel.getByRole("button", { name: "Join waitlist" })).toBeInTheDocument();
  await choose(panel, "r-a", 2);
  expect(panel.getByRole("button", { name: "Join lesson" })).toBeInTheDocument();
  await choose(panel);
  api.post.mockImplementationOnce(() => { waits = []; return reply({ ...entry, status: "withdrawn" }); });
  await userEvent.click(panel.getByRole("button", { name: "Leave waitlist" }));
  expect(await panel.findByRole("button", { name: "Join waitlist" })).toBeInTheDocument();
  expect(api.post.mock.calls[1]).toEqual([groups + "/waitlist/wait-1/withdraw", { request_id: expect.any(String) },
    { _expectedUser: "parent", _expectedBarn: "barn" }]);
});

test("an unconfirmed action retains its request id after closing and reopening Find a lesson time", async () => {
  const panel = await open();
  await choose(panel);
  api.post.mockRejectedValueOnce(new Error("lost response")).mockImplementationOnce(() => {
    home.group_bookings = [booking]; return reply(confirmedJoin);
  });
  await userEvent.click(panel.getByRole("button", { name: "Join lesson" }));
  await panel.findByRole("alert");
  for (let i = 0; i < 2; i++) await userEvent.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await userEvent.click(screen.getByRole("button", { name: "Find group lessons" }));
  const fresh = within(screen.getByRole("region", { name: "Group lessons" }));
  await fresh.findByLabelText("Rider");
  await choose(fresh);
  await userEvent.click(fresh.getByRole("button", { name: "Join lesson" }));
  await screen.findByText("Group lesson booked.");
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
});

test("waiting entries survive discovery failure and can still be withdrawn", async () => {
  waits = [entry];
  const original = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => url === groups ? Promise.reject({ response: { status: 503 } }) : original(url, config));
  const panel = await open();
  await choose(panel);
  expect(panel.getByRole("alert")).toHaveTextContent("Available dates could not be loaded");
  expect(panel.getByText("On the waitlist")).toBeInTheDocument();
  expect(panel.queryByRole("button", { name: "Join lesson" })).toBeNull();
  api.post.mockImplementationOnce(() => { waits = []; return reply({ ...entry, status: "withdrawn" }); });
  await userEvent.click(panel.getByRole("button", { name: "Leave waitlist" }));
  expect(await panel.findByText("No waiting entries for this rider.")).toBeInTheDocument();
});

test("a failed waiting-state read disables every action, even where discovery has a free place", async () => {
  const panel = await open();
  await choose(panel);
  const original = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => url === groups + "/waitlist" ? Promise.reject(new Error("offline")) : original(url, config));
  await userEvent.click(panel.getByRole("button", { name: "Refresh group lessons" }));
  await panel.findByRole("alert");
  expect(panel.queryByRole("button", { name: /^Join|^Leave/ })).toBeNull();
});

test("effective booked substitutes have a roster without acquiring private cancellation controls", async () => {
  home.group_bookings = [booking];
  home.lessons = [{ ...booking, id: booking.lesson_id, group: true, rider_id: "r-b", status: "scheduled", trainer_name: "Tess Temple" }];
  home.cancellable_rider_ids = ["r-a", "r-b"];
  render(view());
  const substitute = within(await screen.findByRole("region", { name: "Ada Amberly lessons" }));
  const original = within(screen.getByRole("region", { name: "Bea Birch lessons" }));
  expect(substitute.getByText("Group lesson")).toBeInTheDocument();
  expect(substitute.queryByRole("button", { name: "Cancel lesson" })).toBeNull();
  expect(original.queryByRole("button", { name: "Show participants" })).toBeNull();
  await userEvent.click(substitute.getByRole("button", { name: "Show participants" }));
  expect(await substitute.findByText("Cal C.")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith(groups + "/group-1/participants", { params: { date: first.date, rider_id: "r-a" },
    _expectedUser: "parent", _expectedBarn: "barn" });
  expect(substitute.getByText("2 booked")).toBeInTheDocument();
});

test("names fail closed on a hidden, malformed, mismatched or refused roster; stale replies cannot restore them", async () => {
  home.group_bookings = [booking];
  render(view());
  const card = within(await screen.findByRole("region", { name: "Ada Amberly lessons" }));
  await userEvent.click(card.getByRole("button", { name: "Show participants" }));
  await card.findByText("Cal C.");
  let delayed;
  participants = () => new Promise(resolve => { delayed = resolve; });
  await userEvent.click(card.getByRole("button", { name: "Refresh participants" }));
  expect(card.queryByText("Cal C.")).toBeNull();
  participants = () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: false, booked_count: 2, booked: ["Never Echo"] });
  await userEvent.click(card.getByRole("button", { name: "Refresh participants" }));
  await card.findByText("Participant names are hidden.");
  await act(async () => delayed({ data: { opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: true, booked_count: 2, booked: ["Cal C."] } }));
  expect(card.queryByText(/Cal C\.|Never Echo/)).toBeNull();
  for (const response of [
    () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: true, booked_count: 2, booked: ["Cal Cobb"] }),
    () => reply({ opening_id: first.opening_id, date: second.date, rider_id: "r-a", show_names: true, booked_count: 2, booked: ["Cal C."] }),
    () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-b", show_names: true, booked_count: 2, booked: ["Cal C."] }),
    () => Promise.reject({ response: { status: 403 } }),
  ]) {
    participants = response;
    await userEvent.click(card.getByRole("button", { name: "Refresh participants" }));
    await card.findByRole("alert");
    expect(card.queryByText(/Cal C/)).toBeNull();
  }
});

test("the lesson's horses show by name with the not-chosen count, with rider names shown or hidden", async () => {
  home.group_bookings = [booking];
  participants = () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: true, booked_count: 3,
    booked: ["Cal C.", "Dee D."], horses: ["Bramble", "Zephyr"], horses_not_chosen: 1 });
  render(view());
  const card = within(await screen.findByRole("region", { name: "Ada Amberly lessons" }));
  await userEvent.click(card.getByRole("button", { name: "Show participants" }));
  const horses = within(await card.findByRole("list", { name: "Horses in this lesson" }));
  expect(horses.getAllByRole("listitem").map(item => item.textContent)).toEqual(["Bramble", "Zephyr"]);
  expect(card.getByText("1 horse not chosen yet.")).toBeInTheDocument();
  participants = () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: false, booked_count: 3,
    booked: [], horses: ["Zephyr"], horses_not_chosen: 2 });
  await userEvent.click(card.getByRole("button", { name: "Refresh participants" }));
  await card.findByText("Participant names are hidden.");
  expect(within(card.getByRole("list", { name: "Horses in this lesson" })).getByText("Zephyr")).toBeInTheDocument();
  expect(card.getByText("2 horses not chosen yet.")).toBeInTheDocument();
  expect(card.queryByText("Bramble")).toBeNull();
});

test("an older answer without horses still shows the riders, and a malformed horse answer fails closed", async () => {
  home.group_bookings = [booking];
  render(view());
  const card = within(await screen.findByRole("region", { name: "Ada Amberly lessons" }));
  await userEvent.click(card.getByRole("button", { name: "Show participants" }));
  await card.findByText("Cal C.");
  expect(card.queryByRole("list", { name: "Horses in this lesson" })).toBeNull();
  expect(card.queryByText(/not chosen yet/)).toBeNull();
  for (const horses of [{ horses: ["Zephyr"] }, { horses_not_chosen: 0 }, { horses: "Zephyr", horses_not_chosen: 0 },
    { horses: [""], horses_not_chosen: 0 }, { horses: [7], horses_not_chosen: 0 }, { horses: [], horses_not_chosen: -1 },
    { horses: [], horses_not_chosen: 1.5 }]) {
    participants = () => reply({ opening_id: first.opening_id, date: first.date, rider_id: "r-a", show_names: true, booked_count: 2,
      booked: ["Cal C."], ...horses });
    await userEvent.click(card.getByRole("button", { name: "Refresh participants" }));
    await card.findByRole("alert");
    expect(card.queryByText(/Cal C|Zephyr/)).toBeNull();
  }
});

test("matching family rider labels require disambiguation before a choice", async () => {
  home.riders = [{ id: "r-a", name: "Ada Amberly" }, { id: "r-b", name: "Ada Anders" }];
  const panel = await open();
  panel.getAllByRole("option", { name: "Ada A." }).forEach(option => expect(option).toBeDisabled());
  fireEvent.change(panel.getByRole("searchbox", { name: /Find your rider/ }), { target: { value: "Anders" } });
  const choice = panel.getByRole("option", { name: "Ada A." });
  expect(choice).toHaveValue("r-b");
  expect(choice).toBeEnabled();
});

test("a pending join cannot report success or refresh another person's workspace", async () => {
  let resolveWrite;
  const page = render(view());
  await userEvent.click(await screen.findByRole("button", { name: "Find a lesson time" }));
  await userEvent.click(await screen.findByRole("button", { name: "Find group lessons" }));
  const panel = within(screen.getByRole("region", { name: "Group lessons" }));
  await panel.findByLabelText("Rider");
  await choose(panel);
  api.post.mockImplementation(() => new Promise(resolve => { resolveWrite = resolve; }));
  await userEvent.click(panel.getByRole("button", { name: "Join lesson" }));
  mockUser = { ...mockUser, id: "someone-else", barn_id: "barn-b" };
  home = { riders: [], lessons: [], allowances: [] };
  page.rerender(view());
  await screen.findByText(/No rider profile/);
  await act(async () => resolveWrite({ data: confirmedJoin }));
  expect(screen.queryByText("Group lesson booked.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Show participants" })).toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === "/my-lessons")).toHaveLength(2);
});

test("an already waiting rider keeps withdrawal and can take a released place by direct join", async () => {
  waits = [entry];
  const panel = await open();
  await choose(panel);
  expect(panel.getByRole("button", { name: "Leave waitlist" })).toBeInTheDocument();
  expect(panel.getByRole("button", { name: "Join lesson" })).toBeInTheDocument();
});

test("a denied group read clears all actions even when the family's other group read succeeds", async () => {
  waits = [entry];
  const panel = await open();
  await choose(panel);
  const original = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => url === groups ? Promise.reject({ response: { status: 404 } }) : original(url, config));
  await userEvent.click(panel.getByRole("button", { name: "Refresh group lessons" }));
  await waitFor(() => expect(screen.queryByRole("region", { name: "Group lessons" })).toBeNull());
  expect(screen.queryByRole("button", { name: "Leave waitlist" })).toBeNull();
  expect(screen.getByRole("heading", { name: "Ada Amberly" })).toBeInTheDocument();
});

test("a group booking read outage leaves the private schedule usable and removes participant controls", async () => {
  home.group_schedule_unavailable = true;
  home.group_bookings = [booking];
  home.lessons = [{ id: "private", rider_id: "r-a", start_time: booking.start_time, trainer_name: "Private Trainer", status: "scheduled" }];
  render(view());
  expect(await screen.findByRole("alert")).toHaveTextContent(/booked group lessons could not be loaded/);
  expect(screen.getByText("Trainer: Private Trainer")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show participants" })).toBeNull();
});

test.each([
  [{ code: "STUDENT_WORKFLOW_BLOCKED", message: "Private diagnostic" }, /guardian or lesson consent setup needs review/i],
  ["Safety Stop blocks lesson/training participation", /Safety Stop currently prevents/],
  [{ code: "rider_busy" }, /scheduling conflict/],
  [{ code: "other", message: "Private diagnostic" }, /This action is unavailable/],
])("known admission refusals display safe family copy", async (detail, message) => {
  const panel = await open();
  await choose(panel);
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
  await userEvent.click(panel.getByRole("button", { name: "Join lesson" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(message);
  expect(panel.queryByText(/Private diagnostic/)).toBeNull();
});

test.each([
  { lesson_id: "a-different-lesson" }, { opening_id: "another-opening" }, { date: second.date }, { rider_id: "r-b" },
])("a historical receipt cannot announce a different current group booking for %o", async difference => {
  const panel = await open();
  await choose(panel);
  api.post.mockImplementationOnce(() => {
    home = { ...home, group_bookings: [{ ...booking, ...difference }] };
    return reply(confirmedJoin);
  });
  await userEvent.click(panel.getByRole("button", { name: "Join lesson" }));
  expect(await screen.findByText("Your earlier booking request was confirmed. Check your current schedule below.")).toBeInTheDocument();
  expect(screen.queryByText("Group lesson booked.")).toBeNull();
});

test("the chosen trainer remains readable outside the date selector when two trainers teach at the same time", async () => {
  dates = [first, { ...first, opening_id: "group-2", trainer_name: "Valerie Villa" }];
  const panel = await open();
  await choose(panel);
  expect(panel.getByText("With Tess T.")).toBeInTheDocument();
  await choose(panel, "r-a", 2);
  expect(panel.getByText("With Valerie V.")).toBeInTheDocument();
  expect(panel.queryByText("With Tess T.")).toBeNull();
  expect(panel.queryByText(/Temple|Villa/)).toBeNull();
});
