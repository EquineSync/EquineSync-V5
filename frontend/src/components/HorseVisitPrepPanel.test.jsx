// FF-26-R004, the horse's side: a provider's visit prep, in the shape core/provider_visit_prep's list view returns.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import HorseVisitPrepPanel, { mayAnswerVisitPrep } from "./HorseVisitPrepPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
let mockUser = { id: "u1", role: "groom", barn_id: "b1" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const READ = "/horses/h1/visit-prep";
const list = (over = {}) => ({
  id: "vp1", template_name: "Farrier visit", horse_id: "h1", day: "2026-12-14", status: "active",
  professional: { user_id: "p1", name: "Pat Farrier" },
  tasks: [
    { key: "t1", label: "Bring him in from the field", assignee_user_id: "u1", outcome: null, note: null, recorded_by: null, recorded_at: null },
    { key: "t2", label: "Pick out the feet", assignee_user_id: "u2", outcome: "done", note: null, recorded_by: "u2", recorded_at: "2026-12-10T09:00:00+00:00" },
  ],
  readiness: [{ key: "q1", label: "Any lameness this week?", answer: null, note: null, recorded_by: null, recorded_at: null }],
  reminders: [{ key: "r1", label: "No bute the day before" }],
  ...over,
});
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u1", role: "groom", barn_id: "b1" };
});

describe("where the switch is off, or the list cannot be read, nothing new shows", () => {
  test.each([
    ["a 404 (the route is not mounted)", () => Promise.reject(refused(404, "Not found"))],
    ["a refusal", () => Promise.reject(refused(403, "Not allowed"))],
    ["a server error", () => Promise.reject(refused(500, "x"))],
    ["a lost connection", () => Promise.reject(new Error("Network Error"))],
    ["an answer that is not a list", () => Promise.resolve({ data: { detail: "x" } })],
    ["no visit prep on the horse", () => Promise.resolve({ data: { items: [] } })],
  ])("%s shows nothing", async (_, answer) => {
    api.get.mockImplementation(answer);
    const { container } = render(<HorseVisitPrepPanel horseId="h1" />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(READ, {}));
    await settle();
    expect(container).toBeEmptyDOMElement();
  });
});

test("tasks say whose they are, only the assignee records one, and reminders are for information only", async () => {
  api.get.mockResolvedValue({ data: { items: [list()] } });
  render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
  const panel = await screen.findByTestId("horse-visit-prep");
  expect(panel).toHaveTextContent("It is optional: nothing follows from leaving it unanswered, and it never completes a care task or records a dose.");
  expect(within(panel).getByTestId("horse-visit-prep-list-vp1")).toHaveTextContent("Farrier visit · for");
  expect(within(panel).getByTestId("horse-visit-prep-list-vp1")).toHaveTextContent("From Pat Farrier");
  const mine = within(panel).getByTestId("horse-visit-prep-task-vp1-t1");
  expect(mine).toHaveTextContent("Task · Assigned to you · Not recorded yet");
  expect(within(mine).getByRole("button", { name: "Record what happened" })).toBeInTheDocument();
  const theirs = within(panel).getByTestId("horse-visit-prep-task-vp1-t2");
  expect(theirs).toHaveTextContent("Task · Assigned to another person · Done, recorded");
  expect(within(theirs).queryByRole("button")).toBeNull();
  const question = within(panel).getByTestId("horse-visit-prep-question-vp1-q1");
  expect(question).toHaveTextContent("Question · Not answered yet");
  expect(within(question).queryByRole("button")).toBeNull();   // not someone the server lets answer
  expect(within(panel).getByTestId("horse-visit-prep-reminder-vp1-r1")).toHaveTextContent("No bute the day before · Reminder, for information only");
});

test("recording a task sends the time last seen and shows the list the server answers with", async () => {
  api.get.mockResolvedValue({ data: { items: [list()] } });
  const after = list({ tasks: [{ ...list().tasks[0], outcome: "done", note: "In at 7", recorded_by: "u1", recorded_at: "2026-12-14T07:05:00+00:00" }, list().tasks[1]] });
  api.post.mockResolvedValueOnce({ data: after });
  render(<HorseVisitPrepPanel horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  expect(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save")).toBeDisabled();
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.change(within(form).getByLabelText("A note (optional)"), { target: { value: " In at 7 " } });
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/visit-prep/vp1/items/t1",
    { value: "done", note: "In at 7", expected_recorded_at: null }, {}));
  await waitFor(() => expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("Task · Assigned to you · Done, recorded"));
  expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("“In at 7”");
  expect(screen.getByTestId("horse-visit-prep-record-vp1-t1-open")).toHaveTextContent("Change");
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("a change made meanwhile is refused in the server's words and the list is read again", async () => {
  api.get.mockResolvedValue({ data: { items: [list()] } });
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."));
  render(<HorseVisitPrepPanel horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Not needed"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect(await within(form).findByRole("alert")).toHaveTextContent("This item changed. Reload it and try again. It has been read again.");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("with no answer to a save the list is read again before anything is resent", async () => {
  api.get.mockResolvedValue({ data: { items: [list()] } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  render(<HorseVisitPrepPanel horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect(await within(form).findByRole("alert"))
    .toHaveTextContent("No answer came back, so the list has been read again. Check whether this was saved before saving again.");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("someone who may answer a question answers it; a refusal says why and stops offering answers", async () => {
  api.get.mockResolvedValue({ data: { items: [list()] } });
  api.post.mockRejectedValueOnce(refused(403, "Only people connected to this horse can answer."));
  render(<HorseVisitPrepPanel horseId="h1" answerable />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-answer-vp1-q1-open"));
  const form = screen.getByTestId("horse-visit-prep-answer-vp1-q1");
  fireEvent.click(within(form).getByLabelText("No"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-answer-vp1-q1-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/visit-prep/vp1/items/q1",
    { value: "no", note: null, expected_recorded_at: null }, {}));
  expect(await screen.findByTestId("horse-visit-prep-refusal")).toHaveTextContent("Only people connected to this horse can answer.");
  expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q1-open")).toBeNull();
  expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q1")).toBeNull();
});

test("an answer someone gave says it was them only for the reader who gave it", async () => {
  const answered = { key: "q1", label: "Any lameness this week?", answer: "unknown", note: null, recorded_by: "u9", recorded_at: "2026-12-11T10:00:00+00:00" };
  api.get.mockResolvedValue({ data: { items: [list({ readiness: [answered] })] } });
  render(<HorseVisitPrepPanel horseId="h1" />);
  expect(await screen.findByTestId("horse-visit-prep-question-vp1-q1")).toHaveTextContent("Unknown, answered");
  expect(screen.getByTestId("horse-visit-prep-question-vp1-q1")).toHaveTextContent("by another person");
  expect(screen.getByTestId("horse-visit-prep-answer-vp1-q1-open")).toHaveTextContent("Change");
});

test("once shown, a failed read keeps the list and says it may be out of date; a refused one takes it away", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [list()] } });
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."));
  render(<HorseVisitPrepPanel horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  api.get.mockRejectedValueOnce(refused(502, "x"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect(await screen.findByTestId("horse-visit-prep-stale")).toHaveTextContent("This may be out of date: it could not be read again.");
  expect(screen.getByTestId("horse-visit-prep-list-vp1")).toBeInTheDocument();
  api.get.mockRejectedValueOnce(refused(403, "Not allowed"));
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."));
  fireEvent.click(within(screen.getByTestId("horse-visit-prep-record-vp1-t1")).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  await waitFor(() => expect(screen.queryByTestId("horse-visit-prep")).toBeNull());
});

describe("who the panel offers answers to, as the server decides it", () => {
  const horse = { id: "h1", barn_id: "b1", owner_id: "o1", secondary_owner_ids: ["o2"], trainer_id: "t1" };
  test.each([
    ["the owner", { id: "o1", role: "owner", barn_id: "b9" }, true],
    ["a second owner", { id: "o2", role: "owner" }, true],
    ["the horse's trainer", { id: "t1", role: "trainer", barn_id: "b9" }, true],
    ["an admin of its barn", { id: "a1", role: "admin", barn_id: "b1" }, true],
    ["a manager of its barn", { id: "m1", role: "barn_manager", barn_id: "b1" }, true],
    ["an admin of another barn", { id: "a2", role: "admin", barn_id: "b2" }, false],
    ["a groom of its barn", { id: "g1", role: "groom", barn_id: "b1" }, false],
    ["another trainer at its barn", { id: "t2", role: "trainer", barn_id: "b1" }, false],
    ["nobody signed in", null, false],
  ])("%s", (_, user, expected) => {
    expect(mayAnswerVisitPrep(user, horse)).toBe(expected);
  });
});
