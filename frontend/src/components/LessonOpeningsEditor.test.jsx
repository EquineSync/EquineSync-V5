import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonOpeningsEditor, { clock } from "./LessonOpeningsEditor";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => null } }));

const riders = [{ id: "r2", full_name: "Ben" }, { id: "r1", full_name: "Ada" }];
const staff = [{ id: "t1", full_name: "Tess", role: "trainer" }, { id: "m1", full_name: "Max", role: "barn_manager" }];
const trainer = { id: "t1", role: "trainer" };
const manager = { id: "m1", role: "barn_manager" };
const opening = { id: "lop_1", version: 4, trainer_user_id: "t1", trainer_name: "Tess", weekday: 1, start: "16:00", duration_min: 45,
  valid_from: "2026-11-10", valid_to: null, audience: { kind: "riders", rider_ids: ["r1"] }, notice_hours: 24, horizon_days: 28,
  status: "active", blackout_dates: ["2026-12-01"], commitments: [] };
let listed;

beforeEach(() => {
  jest.clearAllMocks();
  listed = [opening];
  api.get.mockImplementation(() => Promise.resolve({ data: { openings: listed } }));
});

async function show(user = trainer) {
  render(<LessonOpeningsEditor riders={riders} staff={staff} user={user} />);
  await screen.findByRole("heading", { name: "Lesson openings" });
  return screen.getByRole("form", { name: "Publish an opening" });
}

const fill = async (form, { day = "Thursdays", start = "17:30", from = "2026-11-12" } = {}) => {
  await userEvent.selectOptions(within(form).getByLabelText("Day"), day);
  fireEvent.change(within(form).getByLabelText("Start (barn time)"), { target: { value: start } });
  fireEvent.change(within(form).getByLabelText("First day"), { target: { value: from } });
};

test("it lists the openings with the barn's time, who it's for, the family window, holds and days off", async () => {
  listed = [{ ...opening, commitments: [{ id: "lsc_1", version: 1, rider_id: "r1", starts_on: "2026-11-17", ends_on: null, status: "active" }] }];
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  expect(within(item).getByText(/^Tuesdays at 4:00\sPM barn time · 45 minutes$/)).toBeInTheDocument();
  expect(within(item).getByText("With Tess · From Nov 10, 2026")).toBeInTheDocument();
  expect(within(item).getByText(/For Ada\. Offered in Find a lesson time from 28 days ahead until 24 hours before\./)).toBeInTheDocument();
  expect(within(item).getByText(/Find a lesson time looks 14 days ahead today, so later times aren't shown yet\./)).toBeInTheDocument();
  expect(within(item).getByText(/A day off here hides Tess's times that day.*A request already waiting for that day can't be approved until the day off is removed\./)).toBeInTheDocument();
  expect(within(item).getByText("Held every week for Ada from Nov 17, 2026.")).toBeInTheDocument();
  expect(within(item).getByText(/its day, time and length can't change/)).toBeInTheDocument();
  expect(within(item).getByText("Dec 1, 2026")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/lesson-openings", expect.anything());
});

test("an opening for every rider, with no notice, says so", async () => {
  listed = [{ ...opening, audience: { kind: "all_riders" }, notice_hours: 0, horizon_days: 1, valid_to: "2027-01-05" }];
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  expect(within(item).getByText(/For every rider in the barn\. Offered in Find a lesson time from 1 day ahead until it starts\./)).toBeInTheDocument();
  expect(within(item).queryByText(/aren't shown yet/)).not.toBeInTheDocument();
  expect(within(item).getByText("With Tess · From Nov 10, 2026 until Jan 5, 2027")).toBeInTheDocument();
});

test("the server's weekday 0 is Monday and 6 is Sunday", async () => {
  listed = [{ ...opening, id: "lop_a", weekday: 0 }, { ...opening, id: "lop_b", weekday: 6 }];
  const form = await show();
  expect(within(await screen.findByTestId("lesson-opening-lop_a")).getByText(/^Mondays at/)).toBeInTheDocument();
  expect(within(screen.getByTestId("lesson-opening-lop_b")).getByText(/^Sundays at/)).toBeInTheDocument();
  expect(within(form).getByRole("option", { name: "Mondays" })).toHaveValue("0");
  expect(within(form).getByRole("option", { name: "Sundays" })).toHaveValue("6");
});

test("a barn time reads the same on any clock", () => {
  expect(clock("16:00")).toMatch(/^4:00\sPM$/);
  expect(clock("00:05")).toMatch(/^12:05\sAM$/);
});

test("a trainer publishes their own opening: numbers as numbers, no trainer named, and the form starts again", async () => {
  api.post.mockResolvedValue({ data: {} });
  const form = await show();
  await fill(form);
  fireEvent.change(within(form).getByLabelText("Length in minutes"), { target: { value: "30" } });
  expect(within(form).queryByLabelText("Trainer")).not.toBeInTheDocument();
  await userEvent.click(within(form).getByRole("button", { name: "Publish" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/lesson-openings");
  expect(body).toEqual({ request_id: expect.stringMatching(/^[A-Za-z0-9_-]{6,128}$/), weekday: 3, start: "17:30", duration_min: 30,
    valid_from: "2026-11-12", valid_to: null, notice_hours: 24, horizon_days: 28, audience: { kind: "all_riders" } });
  expect(await screen.findByRole("status")).toHaveTextContent("Published.");
  expect(within(form).getByLabelText("Day")).toHaveValue("");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("management chooses one of the barn's trainers before publishing", async () => {
  api.post.mockResolvedValue({ data: {} });
  const form = await show(manager);
  await fill(form);
  const publish = within(form).getByRole("button", { name: "Publish" });
  expect(publish).toBeDisabled();
  const choice = within(form).getByLabelText("Trainer");
  expect(within(choice).queryByRole("option", { name: "Max" })).not.toBeInTheDocument();
  await userEvent.selectOptions(choice, "t1");
  await userEvent.click(publish);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toMatchObject({ trainer_user_id: "t1" });
});

test("an empty number is never sent as 0", async () => {
  const form = await show();
  await fill(form);
  const publish = within(form).getByRole("button", { name: "Publish" });
  expect(publish).toBeEnabled();
  for (const name of ["Stop offering a time this many hours before", "Offer each time up to this many days ahead", "Length in minutes"]) {
    const field = within(form).getByLabelText(name);
    const was = field.value;
    fireEvent.change(field, { target: { value: "" } });
    expect(publish).toBeDisabled();
    fireEvent.change(field, { target: { value: was } });
  }
  expect(publish).toBeEnabled();
});

test("each required field holds publishing back", async () => {
  const form = await show();
  const publish = within(form).getByRole("button", { name: "Publish" });
  await userEvent.selectOptions(within(form).getByLabelText("Day"), "Thursdays");
  fireEvent.change(within(form).getByLabelText("Start (barn time)"), { target: { value: "17:30" } });
  expect(publish).toBeDisabled(); // no first day
  fireEvent.change(within(form).getByLabelText("First day"), { target: { value: "2026-11-12" } });
  fireEvent.change(within(form).getByLabelText("Start (barn time)"), { target: { value: "" } });
  expect(publish).toBeDisabled(); // no start
  fireEvent.change(within(form).getByLabelText("Start (barn time)"), { target: { value: "17:30" } });
  await userEvent.selectOptions(within(form).getByLabelText("Day"), "");
  expect(publish).toBeDisabled(); // no day
});

test("named riders are sent sorted, and at least one is needed", async () => {
  api.post.mockResolvedValue({ data: {} });
  const form = await show();
  await fill(form);
  await userEvent.click(within(form).getByLabelText("Named riders"));
  const publish = within(form).getByRole("button", { name: "Publish" });
  expect(publish).toBeDisabled();
  await userEvent.click(within(form).getByLabelText("Ben"));
  await userEvent.click(within(form).getByLabelText("Ada"));
  await userEvent.click(publish);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].audience).toEqual({ kind: "riders", rider_ids: ["r1", "r2"] });
});

test("a change sends only what changed, with the version read", async () => {
  api.patch.mockResolvedValue({ data: {} });
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  const form = within(item).getByRole("form", { name: "Change opening lop_1" });
  const save = within(form).getByRole("button", { name: "Save changes" });
  expect(save).toBeDisabled(); // nothing changed yet: the server would refuse it
  fireEvent.change(within(form).getByLabelText("Stop offering a time this many hours before"), { target: { value: "48" } });
  fireEvent.change(within(form).getByLabelText("Last day (optional)"), { target: { value: "2027-03-30" } });
  await userEvent.click(save);
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  const [url, body] = api.patch.mock.calls[0];
  expect(url).toBe("/lesson-openings/lop_1");
  expect(body).toEqual({ request_id: expect.stringMatching(/^[A-Za-z0-9_-]{6,128}$/), version: 4, notice_hours: 48, valid_to: "2027-03-30" });
  expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  expect(within(item).queryByRole("form")).not.toBeInTheDocument();
});

test("clearing the last day sends null, and the riders already named aren't resent", async () => {
  api.patch.mockResolvedValue({ data: {} });
  listed = [{ ...opening, valid_to: "2027-01-05" }];
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  const form = within(item).getByRole("form", { name: "Change opening lop_1" });
  fireEvent.change(within(form).getByLabelText("Last day (optional)"), { target: { value: "" } });
  await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0][1]).toEqual({ request_id: expect.any(String), version: 4, valid_to: null });
});

test("archiving asks first, then sends archived with the version", async () => {
  api.patch.mockResolvedValue({ data: {} });
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Archive" }));
  expect(api.patch).not.toHaveBeenCalled();
  await userEvent.click(within(item).getByRole("button", { name: "Archive it" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0][1]).toEqual({ request_id: expect.any(String), version: 4, status: "archived" });
  expect(await screen.findByRole("status")).toHaveTextContent("Archived. Families no longer see it.");
});

test("a day off is added to, or taken from, the whole list", async () => {
  api.patch.mockResolvedValue({ data: {} });
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-11-24" } });
  await userEvent.click(within(item).getByRole("button", { name: "Add day off" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0][1]).toEqual({ request_id: expect.any(String), version: 4, blackout_dates: ["2026-11-24", "2026-12-01"] });
  await screen.findByText("Day off added.");
  await userEvent.click(within(item).getByRole("button", { name: "Remove day off Dec 1, 2026" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[1][1]).toEqual({ request_id: expect.any(String), version: 4, blackout_dates: [] });
});

test("a refusal shows the server's words in the readable colour, reloads, and a new try is a new request", async () => {
  api.patch.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "opening_has_commitments", message: "A rider holds weeks of this opening." } } } });
  api.patch.mockResolvedValueOnce({ data: {} });
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Archive" }));
  await userEvent.click(within(item).getByRole("button", { name: "Archive it" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("A rider holds weeks of this opening.");
  expect(alert).toHaveClass("text-equine-clay");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await userEvent.click(within(item).getByRole("button", { name: "Archive it" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[1][1].request_id).not.toBe(api.patch.mock.calls[0][1].request_id);
});

test.each([["no reply", { message: "Network Error" }], ["a server error", { response: { status: 503 } }]])(
  "after %s publishing freezes the form and sends the same id and body again", async (_name, failure) => {
    api.post.mockRejectedValueOnce(failure);
    api.post.mockResolvedValueOnce({ data: {} });
    const form = await show();
    await fill(form);
    await userEvent.click(within(form).getByRole("button", { name: "Publish" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Send it again; it will not be done twice.");
    expect(within(form).getByLabelText("Length in minutes")).toBeDisabled(); // what it shows is what a retry sends
    await userEvent.click(within(form).getByRole("button", { name: "Send again" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
    expect(await screen.findByRole("status")).toHaveTextContent("Published.");
    expect(within(form).getByLabelText("Length in minutes")).toBeEnabled();
    expect(within(form).getByRole("button", { name: "Publish" })).toBeInTheDocument();
  });

test("after a change gets no clear answer it is frozen and resent the same; cancelling lets a new change go with a new id", async () => {
  api.patch.mockRejectedValueOnce({ response: { status: 503 } });
  api.patch.mockRejectedValueOnce({ response: { status: 503 } });
  api.patch.mockResolvedValue({ data: {} });
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  let form = within(item).getByRole("form", { name: "Change opening lop_1" });
  fireEvent.change(within(form).getByLabelText("Stop offering a time this many hours before"), { target: { value: "48" } });
  await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Send it again");
  expect(within(form).getByLabelText("Stop offering a time this many hours before")).toBeDisabled();
  await userEvent.click(within(form).getByRole("button", { name: "Send again" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch.mock.calls[1][1]).toEqual(api.patch.mock.calls[0][1]);
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  form = within(item).getByRole("form", { name: "Change opening lop_1" });
  fireEvent.change(within(form).getByLabelText("Stop offering a time this many hours before"), { target: { value: "72" } });
  await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(3));
  expect(api.patch.mock.calls[2][1]).toMatchObject({ version: 4, notice_hours: 72 });
  expect(api.patch.mock.calls[2][1].request_id).not.toBe(api.patch.mock.calls[0][1].request_id);
});

test("a form opened before someone else's change keeps the version it read and says so, rather than undoing that change", async () => {
  api.patch.mockResolvedValue({ data: {} });
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  listed = [{ ...opening, version: 5, notice_hours: 48 }]; // another person's edit, brought in by the next reload
  api.post.mockResolvedValue({ data: {} });
  const publish = screen.getByRole("form", { name: "Publish an opening" });
  await fill(publish);
  await userEvent.click(within(publish).getByRole("button", { name: "Publish" }));
  expect(await within(item).findByText("This opening has changed since you opened it. Cancel and open it again.")).toBeInTheDocument();
  const form = within(item).getByRole("form", { name: "Change opening lop_1" });
  fireEvent.change(within(form).getByLabelText("Offer each time up to this many days ahead"), { target: { value: "21" } });
  await waitFor(() => expect(within(form).getByRole("button", { name: "Save changes" })).toBeEnabled());
  await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0][1]).toEqual({ request_id: expect.any(String), version: 4, horizon_days: 21 });
});

test("while a change form is open, the row's days off wait, so the person's own write can't make the form stale", async () => {
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-11-24" } });
  expect(within(item).getByRole("button", { name: "Add day off" })).toBeDisabled();
  expect(within(item).getByRole("button", { name: "Remove day off Dec 1, 2026" })).toBeDisabled();
  await userEvent.click(within(item).getByRole("button", { name: "Cancel" }));
  expect(within(item).getByRole("button", { name: "Add day off" })).toBeEnabled();
  expect(within(item).getByRole("button", { name: "Remove day off Dec 1, 2026" })).toBeEnabled();
});

test("Change waits while a day off is being sent, so its form opens on the row as it is after", async () => {
  let answer;
  api.patch.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-11-24" } });
  await userEvent.click(within(item).getByRole("button", { name: "Add day off" }));
  expect(within(item).getByRole("button", { name: "Change" })).toBeDisabled();
  answer({ data: {} });
  await screen.findByText("Day off added.");
  await waitFor(() => expect(within(item).getByRole("button", { name: "Change" })).toBeEnabled());
});

test("Cancel waits while a change is being sent", async () => {
  let answer;
  api.patch.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  const form = within(item).getByRole("form", { name: "Change opening lop_1" });
  fireEvent.change(within(form).getByLabelText("Stop offering a time this many hours before"), { target: { value: "48" } });
  await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  expect(within(form).getByRole("button", { name: "Cancel" })).toBeDisabled();
  answer({ data: {} });
  expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
});

test("named riders in another order are no change", async () => {
  listed = [{ ...opening, audience: { kind: "riders", rider_ids: ["r1", "r2"] } }];
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  const form = within(item).getByRole("form", { name: "Change opening lop_1" });
  await userEvent.click(within(form).getByLabelText("Ada"));
  await userEvent.click(within(form).getByLabelText("Ada")); // now listed after Ben
  expect(within(form).getByRole("button", { name: "Save changes" })).toBeDisabled();
});

test("a day off already listed can't be added again", async () => {
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-12-01" } });
  expect(within(item).getByRole("button", { name: "Add day off" })).toBeDisabled();
});

test("archiving says its days off stop applying", async () => {
  await show();
  const item = await screen.findByTestId("lesson-opening-lop_1");
  await userEvent.click(within(item).getByRole("button", { name: "Archive" }));
  expect(within(item).getByText(/its days off stop applying/)).toBeInTheDocument();
});

test("management with no trainers listed is told so and can't publish", async () => {
  render(<LessonOpeningsEditor riders={riders} staff={[staff[1]]} user={manager} />);
  const form = await screen.findByRole("form", { name: "Publish an opening" });
  expect(within(form).getByText("No trainers are listed for this barn yet.")).toBeInTheDocument();
  await fill(form);
  expect(within(form).getByRole("button", { name: "Publish" })).toBeDisabled();
});

test.each([[403], [404]])("a %s hides it: not this person's, or lessons are off", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  const { container } = render(<LessonOpeningsEditor riders={riders} staff={staff} user={trainer} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("any other failure says so and offers another try", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  await show();
  expect(await screen.findByRole("alert")).toHaveTextContent("Lesson openings could not be loaded.");
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("lesson-opening-lop_1")).toBeInTheDocument();
});

test("with nothing published it says so", async () => {
  listed = [];
  await show();
  expect(await screen.findByText("No openings are published.")).toBeInTheDocument();
});

test("every colour class it uses is one the theme defines, and none is a low-contrast text colour", () => {
  const fs = jest.requireActual("fs");
  const path = jest.requireActual("path");
  const defined = new Set(Object.keys(jest.requireActual("../../tailwind.config.js").theme.extend.colors.equine));
  const source = fs.readFileSync(path.join(__dirname, "LessonOpeningsEditor.jsx"), "utf8");
  const used = [...source.matchAll(/[a-z]+-equine-([A-Za-z0-9]+)/g)].map((match) => match[1]);
  expect(used.length).toBeGreaterThan(0);
  expect(used.filter((token) => !defined.has(token))).toEqual([]);
  expect(source).not.toMatch(/text-equine-(platinum|inkSoft|amber|graphite)/);
});
