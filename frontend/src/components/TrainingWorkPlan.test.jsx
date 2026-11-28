import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { api } from "../lib/api";
import TrainingWorkPlan from "./TrainingWorkPlan";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const today = "2024-06-10";
const user = { id: "trainer-one", role: "trainer", barn_id: "barn" };
const requestConfig = { _expectedUser: user.id, _expectedBarn: "barn" };
const horses = [{ id: "apple", name: "Apple" }, { id: "pear", name: "Pear" }];
const accepted = {
  id: "enr-one", horse_id: "apple", trainer_user_id: user.id, state: "accepted",
  terms: { name: "Groundwork program" }, effective_from: "2024-06-01", effective_to: "2024-06-27",
};
const enrollments = [
  accepted,
  { ...accepted, id: "enr-two", trainer_user_id: "another", terms: { name: "Another trainer's program" } },
  { ...accepted, id: "proposed", state: "proposed", terms: { name: "Waiting for agreement" } },
  { ...accepted, id: "ended", state: "ended", terms: { name: "Ended program" } },
];
const item = { id: "session", enrollment_id: "enr-one", horse_id: "apple", date: today, slot: 1, planned_category: "ride", state: "open" };
const fail = (status) => ({ response: { status, data: { detail: "Sensitive detail" } } });
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { resolve, promise };
};
const setup = (props = {}) => {
  const onSaved = jest.fn(), onUnavailable = jest.fn();
  render(<TrainingWorkPlan {...{ user, today, requestConfig, onSaved, onUnavailable }} {...props} />);
  return { onSaved, onUnavailable };
};
const choose = async (label, value) => {
  const control = await screen.findByLabelText(label);
  await act(async () => fireEvent.change(control, { target: { value } }));
};
const open = async () => {
  await choose("Horse", "apple");
  await choose("Enrollment", "enr-one");
  await choose("Planned activity", "ride");
};
const saveButton = () => screen.getByRole("button", { name: "Plan work" });

beforeEach(() => {
  jest.resetAllMocks();
  api.get.mockImplementation((path) => {
    if (path === "/horses") return Promise.resolve({ data: horses });
    if (path === "/horses/apple/training-enrollments") return Promise.resolve({ data: { horse_id: "apple", items: enrollments } });
    throw new Error(`Unexpected path ${path}`);
  });
  api.post.mockResolvedValue({ data: { items: [item], created_dates: [today] } });
});

test("the trainer can add day-assigned work only to their accepted enrollment", async () => {
  setup();
  await open();
  expect(api.get).toHaveBeenCalledWith("/horses", requestConfig);
  expect(api.get).toHaveBeenCalledWith("/horses/apple/training-enrollments", requestConfig);
  expect(screen.queryByRole("option", { name: "Another trainer's program" })).toBeNull();
  expect(screen.queryByRole("option", { name: "Waiting for agreement" })).toBeNull();
  expect(screen.queryByRole("option", { name: "Ended program" })).toBeNull();
  const day = screen.getByLabelText("Work date");
  expect(day).toHaveValue(today);
  expect(day).toHaveAttribute("min", accepted.effective_from);
  expect(day).toHaveAttribute("max", accepted.effective_to);
});

test.each(["admin", "barn_manager"])("%s can plan work in another trainer's accepted enrollment", async (role) => {
  setup({ user: { ...user, role } });
  await choose("Horse", "apple");
  expect(await screen.findByRole("option", { name: "Another trainer's program" })).toBeInTheDocument();
});

test.each(["rider", "parent", "groom", "barn_owner"])("%s is offered no planning entry even with a delegated capability", (role) => {
  setup({ user: { ...user, role, delegated_capabilities: ["training:write"] } });
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByRole("button")).toBeNull();
});

test("day assignment is sent once with the selected date, slot and planned category and its outcome takes focus", async () => {
  const { onSaved } = setup();
  await open();
  await choose("Session slot", "2");
  await choose("Planned activity", "lunge");
  await choose("Work date", "2024-06-12");
  const delay = deferred();
  api.post.mockReturnValueOnce(delay.promise);
  const button = saveButton();
  fireEvent.click(button);
  fireEvent.click(button);
  fireEvent.submit(button.closest("form"));
  expect(button).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/training-enrollments/enr-one/work", {
    date: "2024-06-12", slot: 2, planned_category: "lunge", request_id: expect.any(String),
  }, requestConfig);
  const assigned = { ...item, date: "2024-06-12", slot: 2, planned_category: "lunge" };
  await act(async () => delay.resolve({ data: { items: [assigned], created_dates: [assigned.date] } }));
  expect(await screen.findByText("Work planned for 2024-06-12.")).toHaveFocus();
  expect(onSaved).toHaveBeenCalledWith([assigned], assigned.date);
});

test("an existing work slot is acknowledged without claiming a new assignment", async () => {
  api.post.mockResolvedValueOnce({ data: { items: [item], created_dates: [] } });
  setup();
  await open();
  fireEvent.click(saveButton());
  expect(await screen.findByText("Work was already planned for 2024-06-10.")).toHaveFocus();
});

test("an uncertain save reuses its request ID on retry and a changed plan uses a new one", async () => {
  api.post.mockRejectedValueOnce(fail(503)).mockRejectedValueOnce(fail(503));
  setup();
  await open();
  fireEvent.click(saveButton());
  const message = await screen.findByText(/couldn.t confirm/i);
  expect(message).toHaveFocus();
  fireEvent.click(saveButton());
  await screen.findByText(/couldn.t confirm/i);
  await choose("Session slot", "2");
  fireEvent.click(saveButton());
  const ids = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(ids).toHaveLength(3);
  expect(ids[1]).toBe(ids[0]);
  expect(ids[2]).not.toBe(ids[0]);
  await screen.findByRole("status");
});

test("horse and enrollment reads distinguish loading and a successful empty result", async () => {
  const delay = deferred();
  api.get.mockReturnValueOnce(delay.promise).mockResolvedValueOnce({ data: { horse_id: "apple", items: [] } });
  setup();
  expect(screen.getByText(/loading horses/i)).toBeInTheDocument();
  await act(async () => delay.resolve({ data: horses }));
  await choose("Horse", "apple");
  expect(await screen.findByText("No accepted enrollments are available to plan work for this horse.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Plan work" })).toBeNull();
});

test("a failed horse read offers Try again and an empty successful read names horses", async () => {
  api.get.mockRejectedValueOnce(fail(503)).mockResolvedValueOnce({ data: [] });
  setup();
  expect(await screen.findByText("Horses could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByText(/No horses/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("No horses are available to plan work.")).toBeInTheDocument();
});

test("a failed enrollment read offers Try again and never displays an empty list", async () => {
  api.get.mockResolvedValueOnce({ data: horses }).mockRejectedValueOnce(fail(503));
  setup();
  await choose("Horse", "apple");
  expect(await screen.findByText("Enrollments could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByText(/No accepted enrollments/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("option", { name: "Groundwork program" })).toBeInTheDocument();
});

test("switching horses discards a late response from the previous horse", async () => {
  const first = deferred(), second = deferred();
  api.get.mockResolvedValueOnce({ data: horses }).mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  setup();
  await choose("Horse", "apple");
  expect(screen.getByText(/loading enrollments/i)).toBeInTheDocument();
  await choose("Horse", "pear");
  await act(async () => second.resolve({ data: { horse_id: "pear", items: [] } }));
  await act(async () => first.resolve({ data: { horse_id: "apple", items: [accepted] } }));
  expect(screen.queryByRole("option", { name: "Groundwork program" })).toBeNull();
  expect(screen.getByText(/No accepted enrollments/)).toBeInTheDocument();
});

test.each([[401, "signedOut"], [403, "refused"], [404, "refused"]])("an enrollment read answered %s clears the planner, including when programs are switched off", async (status, kind) => {
  api.get.mockResolvedValueOnce({ data: horses }).mockRejectedValueOnce(fail(status));
  const { onUnavailable } = setup();
  await choose("Horse", "apple");
  if (status === 401) await screen.findByRole("link", { name: "Sign in again" });
  else await screen.findByText("Work planning is unavailable.");
  expect(screen.queryByText("Apple")).toBeNull();
  expect(screen.queryByText("Sensitive detail")).toBeNull();
  expect(onUnavailable).toHaveBeenCalledWith(kind);
});

test.each([[401, "signedOut"], [403, "refused"], [404, "refused"]])("a write answered %s clears what was shown and focuses the neutral outcome", async (status, kind) => {
  api.post.mockRejectedValueOnce(fail(status));
  const { onUnavailable } = setup();
  await open();
  fireEvent.click(saveButton());
  if (status === 401) await screen.findByRole("link", { name: "Sign in again" });
  else await screen.findByText("Work planning is unavailable.");
  const outcome = document.activeElement;
  expect(outcome.textContent).toMatch(status === 401 ? /Sign in again/ : /Work planning is unavailable/);
  expect(outcome).not.toBe(document.body);
  expect(screen.queryByLabelText("Enrollment")).toBeNull();
  expect(screen.queryByText("Sensitive detail")).toBeNull();
  expect(onUnavailable).toHaveBeenCalledWith(kind);
});

test("an enrollment response for a different horse cannot open its planning form", async () => {
  api.get.mockResolvedValueOnce({ data: horses })
    .mockResolvedValueOnce({ data: { horse_id: "pear", items: enrollments } });
  setup();
  await choose("Horse", "apple");
  expect(await screen.findByText("Enrollments could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Plan work" })).toBeNull();
});

test("an incomplete receipt never confirms planning and an uncertain plan may be retried", async () => {
  api.post.mockResolvedValueOnce({ data: {} });
  const { onSaved } = setup();
  await open();
  fireEvent.click(saveButton());
  expect(await screen.findByText(/couldn.t confirm/i)).toHaveFocus();
  expect(onSaved).not.toHaveBeenCalled();
  expect(saveButton()).toBeEnabled();
});

test("a conflicting plan offers a neutral correction and keeps the selected inputs", async () => {
  api.post.mockRejectedValueOnce(fail(409));
  setup();
  await open();
  fireEvent.click(saveButton());
  expect(await screen.findByText(/review the date, slot and enrollment/i)).toHaveFocus();
  expect(screen.getByLabelText("Enrollment")).toHaveValue("enr-one");
  expect(screen.queryByText("Sensitive detail")).toBeNull();
});

test("planning holds the queue controls until its request settles", async () => {
  const onBusyChange = jest.fn(), delay = deferred();
  api.post.mockReturnValueOnce(delay.promise);
  setup({ onBusyChange });
  await open();
  fireEvent.click(saveButton());
  expect(onBusyChange.mock.calls).toEqual([[true]]);
  await act(async () => delay.resolve({ data: { items: [item], created_dates: [today] } }));
  expect(onBusyChange.mock.calls).toEqual([[true], [false]]);
});

test.each([
  ["horse", { items: [{ ...item, horse_id: "pear" }], created_dates: [today] }],
  ["enrollment", { items: [{ ...item, enrollment_id: "different" }], created_dates: [today] }],
  ["slot", { items: [{ ...item, slot: 2 }], created_dates: [today] }],
  ["activity", { items: [{ ...item, planned_category: "other" }], created_dates: [today] }],
  ["date", { items: [{ ...item, date: "2024-06-12" }], created_dates: [today] }],
  ["session id", { items: [{ ...item, id: "" }], created_dates: [today] }],
  ["additional session", { items: [item, item], created_dates: [today] }],
  ["creation date", { items: [item], created_dates: ["2024-06-11"] }],
  ["additional creation date", { items: [item], created_dates: [today, "2024-06-11"] }],
])("a mismatched %s in the receipt cannot confirm the plan", async (_field, data) => {
  api.post.mockResolvedValueOnce({ data });
  const { onSaved } = setup();
  await open();
  fireEvent.click(saveButton());
  expect(await screen.findByText(/couldn.t confirm/i)).toHaveFocus();
  expect(onSaved).not.toHaveBeenCalled();
});
