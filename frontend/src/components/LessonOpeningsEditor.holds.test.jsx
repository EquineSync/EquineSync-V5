import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonOpeningsEditor from "./LessonOpeningsEditor";
import { api } from "../lib/api";

// FF-15-R001 standing holds: hold a rider in an opening every week, and record a hold's last week.
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => null } }));

const riders = [{ id: "r2", full_name: "Ben" }, { id: "r1", full_name: "Ada" }];
const trainer = { id: "t1", role: "trainer" };
const opening = { id: "lop_1", version: 4, trainer_user_id: "t1", trainer_name: "Tess", weekday: 1, start: "16:00", duration_min: 45,
  valid_from: "2026-11-10", valid_to: null, audience: { kind: "riders", rider_ids: ["r1"] }, notice_hours: 24, horizon_days: 14,
  status: "active", blackout_dates: [], commitments: [] };
const held = { id: "lsc_1", version: 2, rider_id: "r1", starts_on: "2026-11-17", ends_on: null, status: "active" };
let listed;

beforeEach(() => {
  jest.clearAllMocks();
  listed = [opening];
  api.get.mockImplementation(() => Promise.resolve({ data: { openings: listed } }));
});

async function row() {
  render(<LessonOpeningsEditor riders={riders} staff={[]} user={trainer} />);
  return screen.findByTestId("lesson-opening-lop_1");
}

const holdButton = (item) => within(item).getByRole("button", { name: /Hold weekly|Send again/ });
const firstWeek = (item) => within(item).getByLabelText("Hold from");

test("holding a rider sends the rider and first week, and offers only the opening's riders", async () => {
  const item = await row();
  const select = within(item).getByLabelText("Rider to hold");
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Ada"]);
  expect(holdButton(item)).toBeDisabled();                          // no first week yet
  expect(firstWeek(item)).toHaveAttribute("min", "2026-11-10");
  fireEvent.change(firstWeek(item), { target: { value: "2026-11-24" } });
  api.post.mockResolvedValue({ data: {} });
  listed = [{ ...opening, version: 5, commitments: [{ ...held, starts_on: "2026-11-24" }] }];
  await userEvent.click(holdButton(item));
  expect(api.post).toHaveBeenCalledWith("/lesson-openings/lop_1/commitments",
    { request_id: expect.any(String), rider_id: "r1", starts_on: "2026-11-24" }, expect.anything());
  expect(await screen.findByRole("status")).toHaveTextContent("Held every week for Ada from Nov 24, 2026.");
  expect(await within(item).findByText("Held every week for Ada from Nov 24, 2026.")).toBeInTheDocument();
  expect(firstWeek(item)).toHaveValue("");                          // the next hold starts from a blank form
  expect(within(item).getByText(/Other families don't see a held time; the rider's own family sees it under Your standing times\./)).toBeInTheDocument();
});

test("an opening for every rider offers every rider, and the choice is sent", async () => {
  listed = [{ ...opening, audience: { kind: "all_riders" }, valid_to: "2027-03-02" }];
  const item = await row();
  const select = within(item).getByLabelText("Rider to hold");
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Ben", "Ada"]);
  expect(firstWeek(item)).toHaveAttribute("max", "2027-03-02");
  await userEvent.selectOptions(select, "r1");
  fireEvent.change(firstWeek(item), { target: { value: "2026-11-24" } });
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(holdButton(item));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].rider_id).toBe("r1");
});

test("an opening whose named riders aren't listed here offers no hold", async () => {
  listed = [{ ...opening, audience: { kind: "riders", rider_ids: ["r9"] } }];
  const item = await row();
  expect(within(item).queryByLabelText("Rider to hold")).not.toBeInTheDocument();
  expect(within(item).queryByRole("button", { name: "Hold weekly" })).not.toBeInTheDocument();
});

test("a lost reply freezes the hold and sends it again unchanged; a refusal ends it", async () => {
  const item = await row();
  fireEvent.change(firstWeek(item), { target: { value: "2026-11-24" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.click(holdButton(item));
  expect(await screen.findByRole("alert")).toHaveTextContent("We could not confirm that. Send it again; it will not be done twice.");
  expect(firstWeek(item)).toBeDisabled();
  expect(within(item).getByLabelText("Rider to hold")).toBeDisabled();
  expect(holdButton(item)).toHaveTextContent("Send again");
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "opening_taken", message: "Another rider holds weeks of this opening from that date." } } } });
  await userEvent.click(holdButton(item));
  const alert = await screen.findByText("Another rider holds weeks of this opening from that date.");
  expect(alert).toHaveClass("text-equine-clay");
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(second).toEqual(first);
  await waitFor(() => expect(firstWeek(item)).toBeEnabled());
  expect(holdButton(item)).toHaveTextContent("Hold weekly");
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(holdButton(item));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].request_id).not.toBe(first.request_id);   // a new try is a new request
});

test("ending a hold sends its version and last week", async () => {
  listed = [{ ...opening, commitments: [held] }];
  const item = await row();
  const hold = within(item).getByTestId("lesson-hold-lsc_1");
  const end = within(hold).getByRole("button", { name: "End hold" });
  const last = within(hold).getByLabelText("Hold until");
  expect(end).toBeDisabled();
  expect(last).toHaveAttribute("min", "2026-11-17");
  fireEvent.change(last, { target: { value: "2026-11-10" } });     // before the hold starts
  expect(end).toBeDisabled();
  fireEvent.change(last, { target: { value: "2026-12-15" } });
  api.post.mockResolvedValue({ data: {} });
  listed = [{ ...opening, version: 5, commitments: [{ ...held, version: 3, status: "ended", ends_on: "2026-12-15" }] }];
  await userEvent.click(end);
  expect(api.post).toHaveBeenCalledWith("/lesson-standing-commitments/lsc_1/end",
    { request_id: expect.any(String), version: 2, ends_on: "2026-12-15" }, expect.anything());
  expect(await screen.findByRole("status")).toHaveTextContent("Hold ended. Ada is held until Dec 15, 2026.");
  expect(await within(item).findByText("Held every week for Ada from Nov 17, 2026 until Dec 15, 2026.")).toBeInTheDocument();
  expect(within(item).queryByRole("button", { name: "End hold" })).not.toBeInTheDocument();   // an ended hold has nothing to end
});

test("a rider no longer the opening's is not sent: the choice falls back to the first listed", async () => {
  listed = [{ ...opening, audience: { kind: "riders", rider_ids: ["r1", "r2"] } }];
  const item = await row();
  await userEvent.selectOptions(within(item).getByLabelText("Rider to hold"), "r1");
  fireEvent.change(firstWeek(item), { target: { value: "2026-11-24" } });
  listed = [{ ...opening, version: 5, audience: { kind: "riders", rider_ids: ["r2"] } }];   // Ada leaves the opening meanwhile
  api.patch.mockResolvedValue({ data: {} });
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-12-22" } });
  await userEvent.click(within(item).getByRole("button", { name: "Add day off" }));        // any write reloads the list
  await screen.findByText("Day off added.");
  const select = within(item).getByLabelText("Rider to hold");
  await waitFor(() => expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Ben"]));
  expect(select).toHaveValue("r2");
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(holdButton(item));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].rider_id).toBe("r2");                                   // what the select shows
});

test("a refused end shows the server's words, reloads, and the next try is a new request", async () => {
  listed = [{ ...opening, commitments: [held] }];
  const item = await row();
  fireEvent.change(within(item).getByLabelText("Hold until"), { target: { value: "2026-12-15" } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "commitment_changed", message: "This commitment changed. Review it again." } } } });
  await userEvent.click(within(item).getByRole("button", { name: "End hold" }));
  expect(await screen.findByText("This commitment changed. Review it again.")).toHaveClass("text-equine-clay");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(within(item).getByRole("button", { name: "End hold" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("while a hold or an end waits on Send again, Change waits too", async () => {
  listed = [{ ...opening, commitments: [held] }];
  const item = await row();
  fireEvent.change(within(item).getByLabelText("Hold until"), { target: { value: "2026-12-15" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.click(within(item).getByRole("button", { name: "End hold" }));
  await screen.findByText(/it will not be done twice/);
  expect(within(item).getByRole("button", { name: "Change" })).toBeDisabled();
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(within(item).getByRole("button", { name: "Send again" }));
  await screen.findByRole("status");
  await waitFor(() => expect(within(item).getByRole("button", { name: "Change" })).toBeEnabled());
});

test("a hold waiting on Send again keeps its controls though no rider is left to choose", async () => {
  const item = await row();
  fireEvent.change(firstWeek(item), { target: { value: "2026-11-24" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.click(holdButton(item));
  await screen.findByText(/it will not be done twice/);
  listed = [{ ...opening, audience: { kind: "riders", rider_ids: ["r9"] } }];              // no rider here is the opening's now
  api.patch.mockResolvedValue({ data: {} });
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-12-22" } });
  await userEvent.click(within(item).getByRole("button", { name: "Add day off" }));
  await screen.findByText("Day off added.");
  await waitFor(() => expect(within(item).queryByRole("button", { name: "Add day off" })).toBeInTheDocument());
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(within(item).getByRole("button", { name: "Send again" }));         // still there to finish the attempt
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
});

test("a hold waiting on Send again shows the rider it sends, though another session took them off the opening", async () => {
  listed = [{ ...opening, audience: { kind: "riders", rider_ids: ["r1", "r2"] } }];
  const item = await row();
  await userEvent.selectOptions(within(item).getByLabelText("Rider to hold"), "r1");
  fireEvent.change(firstWeek(item), { target: { value: "2026-11-24" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.click(holdButton(item));
  await screen.findByText(/it will not be done twice/);
  listed = [{ ...opening, version: 6, audience: { kind: "riders", rider_ids: ["r2"] } }];   // changed elsewhere
  api.patch.mockResolvedValue({ data: {} });
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-12-22" } });
  await userEvent.click(within(item).getByRole("button", { name: "Add day off" }));
  await screen.findByText("Day off added.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  const select = within(item).getByLabelText("Rider to hold");
  expect(select).toBeDisabled();
  expect(select).toHaveValue("r1");                                  // the rider the retry sends
  expect(firstWeek(item)).toHaveValue("2026-11-24");
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(within(item).getByRole("button", { name: "Send again" }));
  expect(await screen.findByText("Held every week for Ada from Nov 24, 2026.")).toBeInTheDocument();
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
});

test("an end that landed behind a lost reply keeps Send again, so Change is not left waiting", async () => {
  listed = [{ ...opening, audience: { kind: "all_riders" }, commitments: [held] }];
  const item = await row();
  fireEvent.change(within(item).getByLabelText("Hold until"), { target: { value: "2026-12-15" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.click(within(item).getByRole("button", { name: "End hold" }));
  await screen.findByText(/it will not be done twice/);
  listed = [{ ...opening, audience: { kind: "all_riders" }, version: 6, commitments: [{ ...held, version: 3, status: "ended", ends_on: "2026-12-15" }] }];
  api.patch.mockResolvedValue({ data: {} });
  fireEvent.change(within(item).getByLabelText("New day off"), { target: { value: "2026-12-22" } });
  await userEvent.click(within(item).getByRole("button", { name: "Add day off" }));
  await screen.findByText("Day off added.");
  await within(item).findByText("Held every week for Ada from Nov 17, 2026 until Dec 15, 2026.");
  expect(within(item).getByRole("button", { name: "Change" })).toBeDisabled();
  api.post.mockResolvedValue({ data: {} });                           // the replay answers as it stands
  await userEvent.click(within(item).getByRole("button", { name: "Send again" }));
  await screen.findByText("Hold ended. Ada is held until Dec 15, 2026.");
  await waitFor(() => expect(within(item).getByRole("button", { name: "Change" })).toBeEnabled());
  expect(within(item).queryByRole("button", { name: "End hold" })).not.toBeInTheDocument();
});

test("the first day of a hold can be its last", async () => {
  listed = [{ ...opening, commitments: [held] }];
  const item = await row();
  fireEvent.change(within(item).getByLabelText("Hold until"), { target: { value: "2026-11-17" } });
  expect(within(item).getByRole("button", { name: "End hold" })).toBeEnabled();
});

test("a lost reply freezes the end and sends it again unchanged", async () => {
  listed = [{ ...opening, commitments: [held] }];
  const item = await row();
  fireEvent.change(within(item).getByLabelText("Hold until"), { target: { value: "2026-12-15" } });
  api.post.mockRejectedValueOnce({ response: { status: 503 } });
  await userEvent.click(within(item).getByRole("button", { name: "End hold" }));
  await screen.findByText(/it will not be done twice/);
  expect(within(item).getByLabelText("Hold until")).toBeDisabled();
  api.post.mockResolvedValue({ data: {} });
  await userEvent.click(within(item).getByRole("button", { name: "Send again" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
});

test("a hold with a last week already set, or ended, offers no end", async () => {
  listed = [{ ...opening, commitments: [{ ...held, ends_on: "2027-01-05" }, { ...held, id: "lsc_2", status: "ended", ends_on: "2027-02-02", starts_on: "2027-01-12" }] }];
  const item = await row();
  expect(within(item).getByText("Held every week for Ada from Nov 17, 2026 until Jan 5, 2027.")).toBeInTheDocument();
  expect(within(item).queryByRole("button", { name: "End hold" })).not.toBeInTheDocument();
  expect(within(item).getByText(/Times after a hold's last day open up again\./)).toBeInTheDocument();
});

test("holding and ending wait while the row's change form is open, and while anything is being sent", async () => {
  listed = [{ ...opening, audience: { kind: "all_riders" }, commitments: [held] }];
  const item = await row();
  fireEvent.change(firstWeek(item), { target: { value: "2027-01-05" } });
  fireEvent.change(within(item).getByLabelText("Hold until"), { target: { value: "2026-12-15" } });
  await userEvent.click(within(item).getByRole("button", { name: "Change" }));
  expect(holdButton(item)).toBeDisabled();
  expect(within(item).getByRole("button", { name: "End hold" })).toBeDisabled();
  await userEvent.click(within(item).getByRole("button", { name: "Cancel" }));
  expect(holdButton(item)).toBeEnabled();
  let answer;
  api.post.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
  await userEvent.click(holdButton(item));
  expect(within(item).getByRole("button", { name: "End hold" })).toBeDisabled();
  expect(holdButton(item)).toBeDisabled();                          // its own send is out too
  answer({ data: {} });
  await screen.findByRole("status");
});
