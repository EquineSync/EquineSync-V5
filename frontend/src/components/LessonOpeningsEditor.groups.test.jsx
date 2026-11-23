import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonOpeningsEditor from "./LessonOpeningsEditor";
import { groupName } from "./GroupLessonFields";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => null } }));

const trainer = { id: "coach", role: "trainer" };
const riders = [{ id: "a", full_name: "Ada Marie Amberly" }, { id: "b", full_name: "Bea Birch" }];
const date = "2026-11-23";
const nextDate = "2026-11-30";
const group = { id: "lop_group", version: 3, group: true, trainer_user_id: trainer.id, trainer_name: "Coach",
  weekday: 0, start: "16:00", duration_min: 45, valid_from: date, status: "active", notice_hours: 0,
  horizon_days: 28, audience: { kind: "group" }, eligible: [{ rider_id: "a", starts_on: null }],
  show_names: true, capacity: 2, commitments: [], blackout_dates: [] };
const roster = { opening_id: group.id, date, show_names: true, capacity: 2, booked_count: 1, waitlist_count: 2,
  booked: ["Ada A."], waitlist: ["Bea B.", "Cal C."] };
const rosterUrl = "/lesson-openings/lop_group/roster";
let rows;
let groupEnabled;
let readRoster;
const reply = (value) => Promise.resolve({ data: value });

beforeEach(() => {
  jest.resetAllMocks();
  rows = [group];
  groupEnabled = true;
  readRoster = () => reply(roster);
  api.get.mockImplementation((url, config) => {
    if (url === "/lesson-openings") return reply({ openings: rows, ...(groupEnabled && { group_lessons_enabled: true }) });
    if (url === rosterUrl) return readRoster(config.params.date);
    throw Error("Unexpected GET " + url);
  });
});

async function editor(directory = riders) {
  render(<LessonOpeningsEditor user={trainer} riders={directory} staff={[]} />);
  if (groupEnabled) await screen.findByLabelText("Opening type");
  return screen.findByRole("form", { name: "Publish an opening" });
}

async function openDate() {
  const card = within(await screen.findByTestId("lesson-opening-lop_group"));
  await userEvent.click(card.getByRole("button", { name: /view roster/i }));
  const field = card.getByLabelText(/roster date/i);
  await act(async () => { fireEvent.change(field, { target: { value: date } }); });
  return { field, card };
}

test("the private editor has no group entry point when the server omits the capability", async () => {
  rows = [];
  groupEnabled = false;
  const form = await editor();
  expect(within(form).queryByLabelText("Opening type")).toBeNull();
  expect(screen.queryByRole("button", { name: /view roster/i })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/lesson-openings"]);
});

test("publishes capacity, eligible riders and start dates, with shortened labels and names shown by default", async () => {
  rows = [];
  const form = within(await editor());
  await userEvent.selectOptions(form.getByLabelText("Opening type"), form.getByRole("option", { name: /group lesson/i }));
  expect(form.getByLabelText("Show participant names")).toBeChecked();
  expect(form.queryByText(/Amberly|Birch/)).toBeNull();
  await userEvent.selectOptions(form.getByLabelText("Day"), "0");
  fireEvent.change(form.getByLabelText("Start (barn time)"), { target: { value: "16:00" } });
  fireEvent.change(form.getByLabelText("First day"), { target: { value: date } });
  fireEvent.change(form.getByLabelText("Capacity"), { target: { value: "3" } });
  await userEvent.click(form.getByRole("checkbox", { name: "Ada A." }));
  fireEvent.change(form.getByLabelText(/eligible from Ada A\./i), { target: { value: nextDate } });
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(form.getByRole("button", { name: "Publish" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/lesson-openings");
  expect(body).toMatchObject({ group: true, capacity: 3, show_names: true, eligible: [{ rider_id: "a", starts_on: nextDate }] });
  expect(body).not.toHaveProperty("audience");
});

test("a roster is for one selected date, with booked and waiting names in separate lists", async () => {
  await editor();
  const { card, field } = await openDate();
  expect(await card.findByRole("list", { name: "Booked riders" })).toHaveTextContent("Ada A.");
  const waiting = within(card.getByRole("list", { name: "Waitlist order" }));
  expect(waiting.getAllByRole("listitem").map((item) => item.textContent)).toEqual(["Bea B.", "Cal C."]);
  expect(card.queryByRole("button", { name: "Hold weekly" })).toBeNull();
  expect(card.queryByText(/For every rider|Amberly|Birch/)).toBeNull();
  readRoster = (requested) => reply({ ...roster, date: requested, booked_count: 0, waitlist_count: 0, booked: [], waitlist: [] });
  await act(async () => { fireEvent.change(field, { target: { value: nextDate } }); });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(rosterUrl, expect.objectContaining({ params: { date: nextDate } })));
  expect(card.queryByText("Ada A.")).toBeNull();
  expect(card.queryByText("Cal C.")).toBeNull();
});

test("saving hidden names sends the versioned toggle and leaves only counts on the roster", async () => {
  await editor();
  const { card } = await openDate();
  await card.findByText("Ada A.");
  await userEvent.click(card.getByRole("button", { name: "Change" }));
  const change = within(card.getByRole("form", { name: "Change opening lop_group" }));
  await userEvent.click(change.getByLabelText("Show participant names"));
  api.patch.mockImplementation(() => { rows = [{ ...group, show_names: false, version: 4 }]; return reply(rows[0]); });
  await userEvent.click(change.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/lesson-openings/lop_group",
    expect.objectContaining({ request_id: expect.any(String), version: 3, show_names: false }), expect.anything()));
  readRoster = () => reply({ ...roster, show_names: false, booked: [], waitlist: [] });
  await openDate();
  expect(await card.findByText(/participant names are hidden/i)).toBeInTheDocument();
  expect(card.getByText("1 booked")).toBeInTheDocument();
  expect(card.getByText("2 waiting")).toBeInTheDocument();
  expect(card.queryByText("Ada A.")).toBeNull();
  expect(card.queryByText("Bea B.")).toBeNull();
});

test("an earlier date's delayed response cannot replace a hidden roster", async () => {
  let resolveOld;
  readRoster = (requested) => requested === date ? new Promise((resolve) => { resolveOld = resolve; })
    : reply({ ...roster, date: requested, show_names: false, booked: [], waitlist: [] });
  await editor();
  const { card, field } = await openDate();
  await waitFor(() => expect(resolveOld).toBeDefined());
  await act(async () => { fireEvent.change(field, { target: { value: nextDate } }); });
  await card.findByText(/participant names are hidden/i);
  await act(async () => resolveOld({ data: roster }));
  expect(card.queryByText("Ada A.")).toBeNull();
  expect(card.queryByText("Cal C.")).toBeNull();
});

test("can pinpoint either of two riders with the same abbreviated name before changing eligibility", async () => {
  rows = [];
  const people = [{ id: "one", full_name: "Riley Smith" }, { id: "two", full_name: "Riley Stone" }];
  const form = within(await editor(people));
  await userEvent.selectOptions(form.getByLabelText("Opening type"), form.getByRole("option", { name: /group lesson/i }));
  const find = form.getByRole("searchbox", { name: "Find an eligible rider" });
  const matching = () => form.getAllByRole("checkbox", { name: "Riley S." });
  expect(matching()).toHaveLength(2);
  matching().forEach((box) => expect(box).toBeDisabled());
  for (const term of ["Smith", "Stone"]) {
    fireEvent.change(find, { target: { value: term } });
    expect(matching()).toHaveLength(1);
    await userEvent.click(matching()[0]);
    expect(matching()[0]).toBeChecked();
  }
  fireEvent.change(find, { target: { value: "" } });
  matching().forEach((box) => expect(box).toBeChecked());
  expect(form.queryByText(/Riley Smith|Riley Stone/)).toBeNull();
});

test("a failed refresh clears previously visible names until a fresh authorized read succeeds", async () => {
  await editor();
  const { card } = await openDate();
  await card.findByText("Ada A.");
  readRoster = () => Promise.reject(new Error("unavailable"));
  await userEvent.click(card.getByRole("button", { name: "Refresh roster" }));
  await card.findByRole("alert");
  expect(card.queryByText("Ada A.")).toBeNull();
  expect(card.queryByText("Cal C.")).toBeNull();
  readRoster = () => reply(roster);
  await userEvent.click(card.getByRole("button", { name: "Refresh roster" }));
  expect(await card.findByText("Ada A.")).toBeInTheDocument();
});

test("an invalid roster response cannot reveal a surname or names for another opening", async () => {
  await editor();
  readRoster = () => reply({ ...roster, booked: ["Ada Marie Amberly"] });
  const { card } = await openDate();
  await card.findByRole("alert");
  expect(card.queryByText(/Amberly/)).toBeNull();
  readRoster = () => reply({ ...roster, opening_id: "another_group" });
  await userEvent.click(card.getByRole("button", { name: "Refresh roster" }));
  await card.findByRole("alert");
  expect(card.queryByText("Ada A.")).toBeNull();
});

test.each([
  ["Ada M. Amberly", "Ada A."], ["Renée de la Cruz", "Renée C."], ["Élodie O’Neill Jr.", "Élodie O."],
  ["Jean-Luc D’Ambrose V", "Jean-Luc D."], ["Oona ßommer", "Oona S."], ["A\u0301da Bell", "Áda B."],
  ["Mononym", "Mononym"], ["r_123", "Rider"], ["someone@example.test", "Rider"], [null, "Rider"],
])("group names disclose only the given name and last initial for %p", (source, expected) => {
  expect(groupName(source)).toBe(expected);
});

test("management must distinguish trainers with the same shortened name before assigning a group", async () => {
  rows = [];
  const staff = [{ id: "coach-1", role: "trainer", full_name: "Jordan Smith" },
    { id: "coach-2", role: "trainer", full_name: "Jordan Stone" }];
  render(<LessonOpeningsEditor user={{ id: "manager", role: "barn_manager" }} staff={staff} riders={riders} />);
  await userEvent.selectOptions(await screen.findByLabelText("Opening type"), "group");
  const form = within(screen.getByRole("form", { name: "Publish an opening" }));
  const select = form.getByRole("combobox", { name: "Trainer" });
  form.getAllByRole("option", { name: "Jordan S." }).forEach((option) => expect(option).toBeDisabled());
  const find = form.getByRole("searchbox", { name: "Find a trainer" });
  fireEvent.change(find, { target: { value: "Smith" } });
  await userEvent.selectOptions(select, "coach-1");
  fireEvent.change(find, { target: { value: "Stone" } });
  expect(select).toHaveValue("");
  await userEvent.selectOptions(select, "coach-2");
  await userEvent.selectOptions(form.getByLabelText("Day"), "0");
  fireEvent.change(form.getByLabelText("Start (barn time)"), { target: { value: "16:00" } });
  fireEvent.change(form.getByLabelText("First day"), { target: { value: date } });
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(form.getByRole("button", { name: "Publish" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toMatchObject({ group: true, trainer_user_id: "coach-2" });
});

test("an unconfirmed group publish keeps its request separate while the private editor is in use", async () => {
  const fillTime = async (form) => {
    await userEvent.selectOptions(form.getByLabelText("Day"), "0");
    fireEvent.change(form.getByLabelText("Start (barn time)"), { target: { value: "16:00" } });
    fireEvent.change(form.getByLabelText("First day"), { target: { value: date } });
  };
  const form = within(await editor());
  await userEvent.selectOptions(form.getByLabelText("Opening type"), "group");
  await fillTime(form);
  await userEvent.click(form.getByRole("checkbox", { name: "Bea B." }));
  api.post.mockRejectedValueOnce(new Error("Lost response"));
  await userEvent.click(form.getByRole("button", { name: "Publish" }));
  await form.findByRole("button", { name: "Send again" });
  const first = api.post.mock.calls[0][1];
  const card = within(screen.getByTestId("lesson-opening-lop_group"));
  await userEvent.click(card.getByRole("button", { name: "Change" }));
  await userEvent.click(card.getByLabelText("Show participant names"));
  api.patch.mockImplementation(() => { groupEnabled = false; rows = []; return reply({}); });
  await userEvent.click(card.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(form.queryByLabelText("Opening type")).toBeNull());
  await fillTime(form);
  api.post.mockImplementation(() => { groupEnabled = true; return reply({}); });
  await userEvent.click(form.getByRole("button", { name: "Publish" }));
  await userEvent.selectOptions(await form.findByLabelText("Opening type"), "group");
  expect(form.getByRole("checkbox", { name: "Bea B." })).toBeChecked();
  await userEvent.click(form.getByRole("button", { name: "Send again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  const [, privateRequest, retry] = api.post.mock.calls.map(([, data]) => data);
  expect(privateRequest.request_id).not.toEqual(first.request_id);
  expect(privateRequest).not.toHaveProperty("group");
  expect(retry).toEqual(first);
});
