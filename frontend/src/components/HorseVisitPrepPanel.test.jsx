// FF-26-R004, the horse's side: a provider's visit prep, with the fields core/provider_visit_prep's list view returns.
// Item keys here say what each item is (t1, q1, r1). The server numbers them i1, i2 and so on; the screen reads a key as given.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import HorseVisitPrepPanel, { mayAnswerVisitPrep, VISIT_PREP_CLOSED } from "./HorseVisitPrepPanel";
import { activeBarn, api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
// A manager of the horse's barn: one of the people the server lets record a task or answer (_still_connected).
let mockUser = { id: "u1", role: "barn_manager", barn_id: "b1" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const READ = "/horses/h1/visit-prep";
const list = (over = {}) => ({
  id: "vp1", template_name: "Farrier visit", horse_id: "h1", horse_name: "Comet", barn_id: "b1", day: "2026-12-14", status: "open",
  created_at: "2026-12-10T09:00:00+00:00", label: "Visit prep",
  professional: { user_id: "p1", name: "Pat Farrier" },
  tasks: [
    { key: "t1", label: "Bring him in from the field", assignee_user_id: "u1", outcome: null, note: null, recorded_by: null, recorded_at: null, history: [] },
    { key: "t2", label: "Pick out the feet", assignee_user_id: "u2", outcome: "done", note: null, recorded_by: "u2", recorded_at: "2026-12-10T09:00:00+00:00", history: [] },
  ],
  readiness: [{ key: "q1", label: "Any lameness this week?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }],
  reminders: [{ key: "r1", label: "No bute the day before" }],
  ...over,
});
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
// A failure that carries no JSON of the app's: the server's own 500, or the gateway in front of it.
const failed = (status, body) => Object.assign(new Error(`status ${status}`), { response: { status, data: body } });
const GATEWAY = "<html><body><h1>502 Bad Gateway</h1></body></html>";
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const reads = () => api.get.mock.calls.filter(([url]) => url === READ).length;
const HORSE = "/horses/h1";
// The list read answers with the lists. The horse read, made only where the page does not say who may answer, answers
// with the horse's row: the server answers it only to a reader whose barn is the horse's.
const HORSE_ROW = { id: "h1", barn_id: "b1", name: "Comet", status: "active", owner_id: "o1", trainer_id: "t1" };
const serveLists = (items) => api.get.mockImplementation((url) => Promise.resolve({ data: url === HORSE ? HORSE_ROW : { items } }));

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u1", role: "barn_manager", barn_id: "b1" };
});

describe("where the switch is off, or the list cannot be read, nothing new shows", () => {
  test.each([
    ["a 404 (the switch is off)", () => Promise.reject(refused(404, "Not found"))],
    ["a refusal", () => Promise.reject(refused(403, "Insufficient permissions"))],
    ["a server error", () => Promise.reject(failed(500, "Internal Server Error"))],
    ["a lost connection", () => Promise.reject(new Error("Network Error"))],
    ["an answer that is not a list", () => Promise.resolve({ data: "<!doctype html><title>Sign in</title>" })],
    ["no visit prep on the horse", () => Promise.resolve({ data: { items: [] } })],
  ])("%s shows nothing", async (_, answer) => {
    api.get.mockImplementation(answer);
    const { container } = render(<HorseVisitPrepPanel horseId="h1" />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(READ, {}));
    await settle();
    expect(container).toBeEmptyDOMElement();
    expect(api.get.mock.calls.map(([url]) => url)).not.toContain(HORSE);
  });
});

test("tasks say whose they are, only the assignee records one, and reminders are for information only", async () => {
  serveLists([list()]);
  render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
  const panel = await screen.findByTestId("horse-visit-prep");
  expect(panel).toHaveTextContent("It is optional: nothing follows from leaving it unanswered, and it never completes a care task or records a dose.");
  expect(within(panel).getByTestId("horse-visit-prep-list-vp1")).toHaveTextContent("Farrier visit · for");
  expect(within(panel).getByTestId("horse-visit-prep-list-vp1")).toHaveTextContent("From Pat Farrier");
  const mine = within(panel).getByTestId("horse-visit-prep-task-vp1-t1");
  expect(mine).toHaveTextContent("Task · Assigned to you · Not recorded yet");
  expect(within(mine).getByRole("button", { name: "Record what happened: Bring him in from the field" })).toHaveTextContent(/^Record what happened$/);
  const theirs = within(panel).getByTestId("horse-visit-prep-task-vp1-t2");
  expect(theirs).toHaveTextContent("Task · Assigned to another person · Done, recorded");
  expect(within(theirs).queryByRole("button")).toBeNull();
  const question = within(panel).getByTestId("horse-visit-prep-question-vp1-q1");
  expect(question).toHaveTextContent("Question · Not answered yet");
  expect(within(question).queryByRole("button")).toBeNull();   // the page said this reader may not answer (answerable={false})
  expect(within(panel).getByTestId("horse-visit-prep-reminder-vp1-r1")).toHaveTextContent("No bute the day before · Reminder, for information only");
});

test("recording a task sends the time last seen and shows the list the server answers with", async () => {
  serveLists([list()]);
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
  expect(screen.getByTestId("horse-visit-prep-record-vp1-t1-open")).toHaveAccessibleName("Change: Bring him in from the field");
  expect(reads()).toBe(1);
});

test("a change made meanwhile is refused in the server's words alone, and a new read of the list is started", async () => {
  serveLists([list()]);
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."));
  render(<HorseVisitPrepPanel horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Not needed"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect((await within(form).findByRole("alert")).textContent).toBe("This item changed. Reload it and try again.");
  expect(reads()).toBe(2);
  expect(within(form).getByLabelText("Not needed")).toBeChecked();   // what was chosen stays
});

test("with no answer to a save the reader is told it may have been saved, and a new read of the list is started", async () => {
  serveLists([list()]);
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  render(<HorseVisitPrepPanel horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect((await within(form).findByRole("alert")).textContent)
    .toBe("No answer came back, so this may have been saved. Check whether it was before saving again.");
  expect(reads()).toBe(2);
});

describe("a server error in answer to a save", () => {
  const save = async (error) => {
    serveLists([list()]);
    api.post.mockRejectedValueOnce(error);
    render(<HorseVisitPrepPanel horseId="h1" />);
    fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
    const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
    fireEvent.click(within(form).getByLabelText("Done"));
    fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
    return form;
  };

  test.each([
    ["the server's own 500", failed(500, "Internal Server Error")],
    ["a gateway's page", failed(502, GATEWAY)],
  ])("%s does not say whether it was saved, so the reader is told it may have been and a new read of the list is started", async (_, error) => {
    const form = await save(error);
    expect((await within(form).findByRole("alert")).textContent)
      .toBe("An error came back, so this may have been saved. Check whether it was before saving again.");
    expect(reads()).toBe(2);
    expect(within(form).getByLabelText("Done")).toBeChecked();   // what was chosen stays
  });

  // The record route answers 503 with these words when the barns of the horses the provider is granted cannot be read
  // (core/provider_access.provider_grants, reached through _granted), which is before anything is written. A server
  // error that has the app's words says what happened itself, so those are what the reader is shown.
  test("a 503 that says provider access is unavailable shows those words alone, and the list is not read again", async () => {
    const words = "Provider access is temporarily unavailable";
    const form = await save(refused(503, words));
    expect((await within(form).findByRole("alert")).textContent).toBe(words);
    expect(reads()).toBe(1);
  });
});

test("someone who may answer a question answers it, and the answer shows as theirs", async () => {
  serveLists([list()]);
  const answered = { ...list().readiness[0], answer: "no", note: "Sound all week", recorded_by: "u1", recorded_at: "2026-12-12T08:00:00+00:00" };
  api.post.mockResolvedValueOnce({ data: list({ readiness: [answered] }) });
  render(<HorseVisitPrepPanel horseId="h1" answerable />);
  expect(await screen.findByTestId("horse-visit-prep-answer-vp1-q1-open")).toHaveAccessibleName("Answer: Any lameness this week?");
  fireEvent.click(screen.getByTestId("horse-visit-prep-answer-vp1-q1-open"));
  const form = screen.getByTestId("horse-visit-prep-answer-vp1-q1");
  fireEvent.click(within(form).getByLabelText("No"));
  fireEvent.change(within(form).getByLabelText("A note (optional)"), { target: { value: "Sound all week" } });
  fireEvent.click(within(form).getByTestId("horse-visit-prep-answer-vp1-q1-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/visit-prep/vp1/items/q1",
    { value: "no", note: "Sound all week", expected_recorded_at: null }, {}));
  await waitFor(() => expect(screen.getByTestId("horse-visit-prep-question-vp1-q1")).toHaveTextContent("No, answered"));
  expect(screen.getByTestId("horse-visit-prep-question-vp1-q1")).toHaveTextContent("by you");
  expect(screen.getByTestId("horse-visit-prep-answer-vp1-q1-open")).toHaveTextContent("Change");
});

describe("an answer the server refuses", () => {
  const REFUSAL = "You are not connected to this horse.";
  const second = { key: "q2", label: "Shoes on all round?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] };
  const refuse = async () => {
    serveLists([list({ readiness: [list().readiness[0], second] })]);
    api.post.mockRejectedValueOnce(refused(403, REFUSAL));
    render(<HorseVisitPrepPanel horseId="h1" answerable />);
    fireEvent.click(await screen.findByTestId("horse-visit-prep-answer-vp1-q1-open"));
    const form = screen.getByTestId("horse-visit-prep-answer-vp1-q1");
    fireEvent.click(within(form).getByLabelText("No"));
    fireEvent.change(within(form).getByLabelText("A note (optional)"), { target: { value: "Sound all week" } });
    fireEvent.click(within(form).getByTestId("horse-visit-prep-answer-vp1-q1-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/visit-prep/vp1/items/q1",
      { value: "no", note: "Sound all week", expected_recorded_at: null }, {}));
    return form;
  };

  test("says why in the server's words, keeps what was typed, and offers no further answer", async () => {
    const form = await refuse();
    expect((await within(form).findByRole("alert")).textContent).toBe(REFUSAL);
    expect(within(form).getByLabelText("No")).toBeChecked();
    expect(within(form).getByLabelText("A note (optional)")).toHaveValue("Sound all week");
    expect(within(form).getByTestId("horse-visit-prep-answer-vp1-q1-save")).toBeDisabled();
    expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q2-open")).toBeNull();   // the other question is no longer offered
    expect(screen.getAllByText(REFUSAL)).toHaveLength(1);   // said once, in the form
    // Nor is their own task: the server puts a task through the same checks before it looks at whose the task is.
    expect(screen.queryByTestId("horse-visit-prep-record-vp1-t1-open")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("once that form is closed the panel says why no answer is offered", async () => {
    const form = await refuse();
    await within(form).findByRole("alert");
    fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));
    expect(await screen.findByTestId("horse-visit-prep-refusal")).toHaveTextContent(REFUSAL);
    expect(screen.getAllByText(REFUSAL)).toHaveLength(1);
    expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q1")).toBeNull();
    expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q1-open")).toBeNull();
    expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q2-open")).toBeNull();
  });

  test("a second form open at that moment keeps what was typed in it too", async () => {
    serveLists([list({ readiness: [list().readiness[0], second] })]);
    api.post.mockRejectedValueOnce(refused(403, REFUSAL));
    render(<HorseVisitPrepPanel horseId="h1" answerable />);
    fireEvent.click(await screen.findByTestId("horse-visit-prep-answer-vp1-q1-open"));
    fireEvent.click(screen.getByTestId("horse-visit-prep-answer-vp1-q2-open"));
    const other = screen.getByTestId("horse-visit-prep-answer-vp1-q2");
    fireEvent.change(within(other).getByLabelText("A note (optional)"), { target: { value: "Fronts only" } });
    const form = screen.getByTestId("horse-visit-prep-answer-vp1-q1");
    fireEvent.click(within(form).getByLabelText("Yes"));
    fireEvent.click(within(form).getByTestId("horse-visit-prep-answer-vp1-q1-save"));
    expect((await within(form).findByRole("alert")).textContent).toBe(REFUSAL);
    expect(within(other).getByLabelText("A note (optional)")).toHaveValue("Fronts only");
    expect(within(other).getByTestId("horse-visit-prep-answer-vp1-q2-save")).toBeDisabled();
    expect(within(other).getByRole("alert").textContent).toBe(REFUSAL);
    expect(screen.getAllByText(REFUSAL)).toHaveLength(2);   // once in each open form
    expect(screen.queryByTestId("horse-visit-prep-refusal")).toBeNull();   // the panel does not say it again above them
  });

  test("a task form open at that moment keeps what was typed, says why, and has nothing to send", async () => {
    serveLists([list()]);
    api.post.mockRejectedValueOnce(refused(403, REFUSAL));
    render(<HorseVisitPrepPanel horseId="h1" answerable />);
    fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
    const task = screen.getByTestId("horse-visit-prep-record-vp1-t1");
    fireEvent.click(within(task).getByLabelText("Done"));
    fireEvent.change(within(task).getByLabelText("A note (optional)"), { target: { value: "In at 7" } });
    fireEvent.click(screen.getByTestId("horse-visit-prep-answer-vp1-q1-open"));
    const form = screen.getByTestId("horse-visit-prep-answer-vp1-q1");
    fireEvent.click(within(form).getByLabelText("Yes"));
    fireEvent.click(within(form).getByTestId("horse-visit-prep-answer-vp1-q1-save"));
    expect((await within(form).findByRole("alert")).textContent).toBe(REFUSAL);
    expect(within(task).getByRole("alert").textContent).toBe(REFUSAL);
    expect(within(task).getByLabelText("Done")).toBeChecked();
    expect(within(task).getByLabelText("A note (optional)")).toHaveValue("In at 7");
    expect(within(task).getByTestId("horse-visit-prep-record-vp1-t1-save")).toBeDisabled();
    fireEvent.submit(task);
    expect(api.post).toHaveBeenCalledTimes(1);   // the refused answer alone
    // With the answer's form closed the task's still says it, so the panel does not; with both closed the panel does.
    fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));
    expect(screen.getAllByText(REFUSAL)).toHaveLength(1);
    expect(screen.queryByTestId("horse-visit-prep-refusal")).toBeNull();
    fireEvent.click(within(task).getByRole("button", { name: "Cancel" }));
    expect(await screen.findByTestId("horse-visit-prep-refusal")).toHaveTextContent(REFUSAL);
    expect(screen.queryByTestId("horse-visit-prep-record-vp1-t1-open")).toBeNull();
  });
});

// A task's refusal shows in that task's form, in the server's words, and the panel reads nothing more from it. The
// sentence seeded here is the one record() sends when the person is not connected to the horse, and that covers their
// answers as well: an answer stays offered here, and the first one saved gets the same sentence and withdraws the rest
// (the tests above).
test("a task the server refuses says so in its own form, in the server's words, and nothing else on the panel changes", async () => {
  serveLists([list()]);
  api.post.mockRejectedValueOnce(refused(403, "You are not connected to this horse."));
  render(<HorseVisitPrepPanel horseId="h1" answerable />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect((await within(form).findByRole("alert")).textContent).toBe("You are not connected to this horse.");
  expect(within(form).getByLabelText("Done")).toBeChecked();
  expect(screen.queryByTestId("horse-visit-prep-refusal")).toBeNull();
  expect(screen.getByTestId("horse-visit-prep-answer-vp1-q1-open")).toBeInTheDocument();
  expect(reads()).toBe(1);
});

test("an answer someone gave says it was them only for the reader who gave it", async () => {
  const answered = { key: "q1", label: "Any lameness this week?", answer: "unknown", note: null, recorded_by: "u9", recorded_at: "2026-12-11T10:00:00+00:00", history: [] };
  serveLists([list({ readiness: [answered] })]);
  render(<HorseVisitPrepPanel horseId="h1" answerable />);
  expect(await screen.findByTestId("horse-visit-prep-question-vp1-q1")).toHaveTextContent("Unknown, answered");
  expect(screen.getByTestId("horse-visit-prep-question-vp1-q1")).toHaveTextContent("by another person");
  expect(screen.getByTestId("horse-visit-prep-answer-vp1-q1-open")).toHaveTextContent("Change");
});

test("once shown, a failed read keeps the list and says it may be out of date; a refused one takes it away", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [list()] } });
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."));
  render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  api.get.mockRejectedValueOnce(failed(502, GATEWAY));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect(await screen.findByTestId("horse-visit-prep-stale")).toHaveTextContent("This may be out of date: it could not be read again.");
  expect(screen.getByTestId("horse-visit-prep-list-vp1")).toBeInTheDocument();
  api.get.mockRejectedValueOnce(refused(403, "Insufficient permissions"));
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."));
  fireEvent.click(within(screen.getByTestId("horse-visit-prep-record-vp1-t1")).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  await waitFor(() => expect(screen.queryByTestId("horse-visit-prep")).toBeNull());
});

describe("who the panel offers answers to, as the server decides it", () => {
  const horse = { id: "h1", barn_id: "b1", owner_id: "o1", secondary_owner_ids: ["o2"], trainer_id: "t1" };
  test.each([
    ["the owner", { id: "o1", role: "horse_owner", barn_id: "b9" }, true],
    ["a second owner", { id: "o2", role: "horse_owner" }, true],
    ["the horse's trainer", { id: "t1", role: "trainer", barn_id: "b9" }, true],
    ["an admin of its barn", { id: "a1", role: "admin", barn_id: "b1", home_barn_id: "b1" }, true],
    ["a manager of its barn", { id: "m1", role: "barn_manager", barn_id: "b1", home_barn_id: "b1" }, true],
    ["an admin of another barn", { id: "a2", role: "admin", barn_id: "b2", home_barn_id: "b2" }, false],
    ["a groom of its barn", { id: "g1", role: "groom", barn_id: "b1", home_barn_id: "b1" }, false],
    // Someone with more than one barn, as /auth/me sends them: role and barn_id are those of the barn they are working
    // in, home_barn_id is the stored account's, and `barns` lists each barn (core/active_barn). The server reads the
    // stored account, so the home barn decides.
    ["an admin of its barn through a second-barn membership, whose home barn is another",
      { id: "a3", role: "admin", barn_id: "b1", home_barn_id: "b7", workspace: "barn", barns: [
        { barn_id: "b7", role: "groom", home: true, name: "Home Farm", active: false },
        { barn_id: "b1", role: "admin", home: false, name: "Hillside Barn", active: true }] }, false],
    ["a manager of its barn, at home there, who also belongs to another barn",
      { id: "m2", role: "barn_manager", barn_id: "b1", home_barn_id: "b1", barns: [
        { barn_id: "b1", role: "barn_manager", home: true, name: "Hillside Barn", active: true },
        { barn_id: "b3", role: "groom", home: false, name: "River Farm", active: false }] }, true],
    ["another trainer at its barn", { id: "t2", role: "trainer", barn_id: "b1" }, false],
    ["an owner who is a minor", { id: "o1", role: "horse_owner", minor_status: "minor_13_to_17" }, false],
    ["an owner on a rider account that holds a 16-year-old's date of birth", { id: "o1", role: "rider", barn_id: "b9", birthdate: `${new Date().getFullYear() - 16}-01-01`, minor_status: "minor_13_to_17" }, false],
    // Only the account's own age withholds an answer. /auth/me's needs_birthdate is not part of the rule: with the
    // date-of-birth step off it follows the role in the barn being worked in, where the server reads the stored role,
    // and the server also reads a barn's records, which this screen is not sent. These two are offered the answer and
    // the server decides.
    ["an owner on a rider account that is asked for its date of birth (the server refuses one with no age anywhere, in its own words)",
      { id: "o1", role: "rider", barn_id: "b9", needs_birthdate: true }, true],
    ["an owner whose stored role is not rider, working in a second barn as a rider and so asked for a date of birth (the server takes the answer)",
      { id: "o1", role: "rider", barn_id: "b9", home_barn_id: "b7", workspace: "barn", needs_birthdate: true, barns: [
        { barn_id: "b7", role: "horse_owner", home: true, name: "Home Farm", active: false },
        { barn_id: "b9", role: "rider", home: false, name: "River Farm", active: true }] }, true],
    ["an owner on a rider account that holds an adult's date of birth", { id: "o1", role: "rider", barn_id: "b9", birthdate: "1990-05-01", minor_status: "adult" }, true],
    ["nobody signed in", null, false],
  ])("%s", (_, user, expected) => {
    expect(mayAnswerVisitPrep(user, horse)).toBe(expected);
  });
});

test("once the provider's access has ended, the first refusal saying so replaces that list's buttons with the server's sentence", async () => {
  const other = list({ id: "vp2", template_name: "Vet visit", tasks: [{ ...list().tasks[0] }] });
  serveLists([list(), other]);
  api.post.mockRejectedValueOnce(refused(409, VISIT_PREP_CLOSED));
  render(<HorseVisitPrepPanel horseId="h1" answerable />);
  fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
  const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
  fireEvent.click(within(form).getByLabelText("Done"));
  fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
  expect(await screen.findByTestId("horse-visit-prep-closed-vp1")).toHaveTextContent(VISIT_PREP_CLOSED);
  const closed = screen.getByTestId("horse-visit-prep-list-vp1");
  expect(within(closed).queryByRole("button")).toBeNull();   // neither Record nor Answer
  expect(within(closed).getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("Not recorded yet");
  expect(reads()).toBe(1);   // nothing to read again: no save can succeed on it
  const open = screen.getByTestId("horse-visit-prep-list-vp2");
  expect(within(open).getByTestId("horse-visit-prep-record-vp2-t1-open")).toBeInTheDocument();
  expect(within(open).getByTestId("horse-visit-prep-answer-vp2-q1-open")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-visit-prep-closed-vp2")).toBeNull();
});

describe("where the page does not say who may answer, the panel reads the horse to decide", () => {
  const horse = { id: "h1", barn_id: "b1", owner_id: "o1", trainer_id: "t1" };
  const serveWith = (horseAnswer) => api.get.mockImplementation((url) => (url === READ
    ? Promise.resolve({ data: { items: [list()] } }) : url === HORSE ? horseAnswer() : Promise.reject(refused(404, "Not found"))));
  test.each([
    ["the horse's owner is offered answers", { id: "o1", role: "horse_owner", barn_id: "b1" }, () => Promise.resolve({ data: horse }), true],
    ["the horse's trainer is offered answers", { id: "t1", role: "trainer", barn_id: "b1" }, () => Promise.resolve({ data: horse }), true],
    ["a reader the horse does not name as owner or trainer (an active leasee reads, but the server takes no answer) is not", { id: "l1", role: "rider", barn_id: "b1" }, () => Promise.resolve({ data: horse }), false],
    ["an owner who is a minor is not", { id: "o1", role: "horse_owner", barn_id: "b1", minor_status: "minor_13_to_17" }, () => Promise.resolve({ data: horse }), false],
    ["an owner on a rider account that is asked for its date of birth is offered answers (the server decides)", { id: "o1", role: "rider", barn_id: "b1", needs_birthdate: true }, () => Promise.resolve({ data: horse }), true],
    ["nobody is, when the horse cannot be read", { id: "o1", role: "horse_owner", barn_id: "b1" }, () => Promise.reject(refused(404, "Horse not found")), false],
  ])("%s", async (_, user, horseAnswer, offered) => {
    mockUser = user;
    serveWith(horseAnswer);
    render(<HorseVisitPrepPanel horseId="h1" />);
    await screen.findByTestId("horse-visit-prep-question-vp1-q1");
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(HORSE, {}));
    await settle();
    expect(Boolean(screen.queryByTestId("horse-visit-prep-answer-vp1-q1-open"))).toBe(offered);
  });

  test("a page that says who may answer is taken at its word, and the horse is not read", async () => {
    mockUser = { id: "l1", role: "rider", barn_id: "b1" };
    serveWith(() => Promise.resolve({ data: horse }));
    render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
    await screen.findByTestId("horse-visit-prep-question-vp1-q1");
    await settle();
    expect(api.get.mock.calls.map(([url]) => url)).not.toContain(HORSE);
    expect(screen.queryByTestId("horse-visit-prep-answer-vp1-q1-open")).toBeNull();
  });
});

test("of two saves on their way, the older one's answer does not replace the newer one's: the list is read again", async () => {
  const both = (t1, t3) => list({ tasks: [{ ...list().tasks[0], ...t1 }, { ...list().tasks[0], key: "t3", label: "Groom him", ...t3 }] });
  const done = (at) => ({ outcome: "done", recorded_by: "u1", recorded_at: at });
  api.get.mockResolvedValueOnce({ data: { items: [both({}, {})] } });
  const answers = [];
  api.post.mockImplementation(() => new Promise((resolve) => { answers.push(resolve); }));
  render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
  for (const key of ["t1", "t3"]) {
    fireEvent.click(await screen.findByTestId(`horse-visit-prep-record-vp1-${key}-open`));
    const form = screen.getByTestId(`horse-visit-prep-record-vp1-${key}`);
    fireEvent.click(within(form).getByLabelText("Done"));
    fireEvent.click(within(form).getByTestId(`horse-visit-prep-record-vp1-${key}-save`));
  }
  await waitFor(() => expect(answers).toHaveLength(2));
  await act(async () => { answers[1]({ data: both(done("2026-12-14T07:00:00+00:00"), done("2026-12-14T07:01:00+00:00")) }); });
  expect(screen.getByTestId("horse-visit-prep-task-vp1-t3")).toHaveTextContent("Done, recorded");
  api.get.mockResolvedValueOnce({ data: { items: [both(done("2026-12-14T07:00:00+00:00"), done("2026-12-14T07:01:00+00:00"))] } });
  await act(async () => { answers[0]({ data: both(done("2026-12-14T07:00:00+00:00"), {}) }); });   // written before the newer save
  await waitFor(() => expect(reads()).toBe(2));
  await settle();
  expect(screen.getByTestId("horse-visit-prep-task-vp1-t3")).toHaveTextContent("Done, recorded");
  expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("Done, recorded");
});

test("where no list has a question, the horse is not read to decide who may answer", async () => {
  serveLists([list({ readiness: [] })]);
  render(<HorseVisitPrepPanel horseId="h1" />);
  await screen.findByTestId("horse-visit-prep-task-vp1-t1");
  await settle();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain(HORSE);
});

test("a read already on its way when a save answers does not put back what the save replaced", async () => {
  const both = (t3) => list({ tasks: [{ ...list().tasks[0] }, { ...list().tasks[0], key: "t3", label: "Groom him", ...t3 }] });
  let lateRead;
  const t3Done = { outcome: "done", recorded_by: "u1", recorded_at: "2026-12-14T07:01:00+00:00" };
  api.get.mockResolvedValueOnce({ data: { items: [both({})] } })
    .mockImplementationOnce(() => new Promise((resolve) => { lateRead = resolve; }))
    .mockResolvedValueOnce({ data: { items: [both(t3Done)] } });
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."))
    .mockResolvedValueOnce({ data: both(t3Done) });
  render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
  for (const key of ["t1", "t3"]) {   // t1 is refused as changed, which reads the list again; t3 is saved meanwhile
    fireEvent.click(await screen.findByTestId(`horse-visit-prep-record-vp1-${key}-open`));
    const form = screen.getByTestId(`horse-visit-prep-record-vp1-${key}`);
    fireEvent.click(within(form).getByLabelText("Done"));
    fireEvent.click(within(form).getByTestId(`horse-visit-prep-record-vp1-${key}-save`));
    if (key === "t1") await waitFor(() => expect(lateRead).toBeDefined());
  }
  await waitFor(() => expect(screen.getByTestId("horse-visit-prep-task-vp1-t3")).toHaveTextContent("Done, recorded"));
  await waitFor(() => expect(reads()).toBe(3));   // the read on its way is replaced by one started after the save's answer
  await act(async () => { lateRead({ data: { items: [both({})] } }); });   // started before the save, so older than its answer
  expect(screen.getByTestId("horse-visit-prep-task-vp1-t3")).toHaveTextContent("Done, recorded");
  expect(screen.queryByTestId("horse-visit-prep-stale")).toBeNull();
});

test("a save on one list answered while another list's read again is on its way reads again, so that list is not left as it was", async () => {
  const other = list({ id: "vp2", template_name: "Vet visit", readiness: [], tasks: [{ ...list().tasks[0] }] });
  const done = (by) => ({ outcome: "done", recorded_by: by, recorded_at: "2026-12-14T07:01:00+00:00" });
  const vp1Now = list({ tasks: [{ ...list().tasks[0], ...done("u1") }, list().tasks[1]] });   // recorded meanwhile from the reader's other device: only its assignee records a task
  const vp2Saved = { ...other, tasks: [{ ...other.tasks[0], ...done("u1") }] };
  let lateRead;
  api.get.mockResolvedValueOnce({ data: { items: [list(), other] } })
    .mockImplementationOnce(() => new Promise((resolve) => { lateRead = resolve; }))
    .mockResolvedValueOnce({ data: { items: [vp1Now, vp2Saved] } });
  api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."))
    .mockResolvedValueOnce({ data: vp2Saved });
  render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
  for (const id of ["vp1", "vp2"]) {   // vp1 is refused as changed, which reads the lists again; vp2 is saved meanwhile
    fireEvent.click(await screen.findByTestId(`horse-visit-prep-record-${id}-t1-open`));
    const form = screen.getByTestId(`horse-visit-prep-record-${id}-t1`);
    fireEvent.click(within(form).getByLabelText("Done"));
    fireEvent.click(within(form).getByTestId(`horse-visit-prep-record-${id}-t1-save`));
    if (id === "vp1") await waitFor(() => expect(lateRead).toBeDefined());
  }
  await waitFor(() => expect(reads()).toBe(3));
  await waitFor(() => expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("Done, recorded"));
  await act(async () => { lateRead({ data: { items: [list(), other] } }); });   // older than vp2's answer: set aside
  expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).toHaveTextContent("Done, recorded");
  expect(screen.getByTestId("horse-visit-prep-task-vp2-t1")).toHaveTextContent("Done, recorded");
});

describe("a save answered beside reads of the lists", () => {
  const both = (t3) => list({ tasks: [{ ...list().tasks[0] }, { ...list().tasks[0], key: "t3", label: "Groom him", ...t3 }] });
  const t3Done = { outcome: "done", recorded_by: "u1", recorded_at: "2026-12-14T07:01:00+00:00" };
  const record = async (key) => {
    fireEvent.click(await screen.findByTestId(`horse-visit-prep-record-vp1-${key}-open`));
    const form = screen.getByTestId(`horse-visit-prep-record-vp1-${key}`);
    fireEvent.click(within(form).getByLabelText("Done"));
    fireEvent.click(within(form).getByTestId(`horse-visit-prep-record-vp1-${key}-save`));
  };

  test("shows its answer while the read that replaces one on its way fails, marked as possibly out of date", async () => {
    let lateRead;
    api.get.mockResolvedValueOnce({ data: { items: [both({})] } })
      .mockImplementationOnce(() => new Promise((resolve) => { lateRead = resolve; }))
      .mockRejectedValueOnce(failed(502, GATEWAY));
    api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."))
      .mockResolvedValueOnce({ data: both(t3Done) });
    render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
    await record("t1");
    await waitFor(() => expect(lateRead).toBeDefined());
    await record("t3");
    await waitFor(() => expect(reads()).toBe(3));
    expect(await screen.findByTestId("horse-visit-prep-stale")).toBeInTheDocument();
    await act(async () => { lateRead({ data: { items: [both({})] } }); });
    expect(screen.getByTestId("horse-visit-prep-task-vp1-t3")).toHaveTextContent("Done, recorded");
  });

  test("reads nothing more once the reads before it have ended, a failed one included", async () => {
    api.get.mockResolvedValueOnce({ data: { items: [both({})] } }).mockRejectedValueOnce(failed(502, GATEWAY));
    api.post.mockRejectedValueOnce(refused(409, "This item changed. Reload it and try again."))
      .mockResolvedValueOnce({ data: both(t3Done) });
    render(<HorseVisitPrepPanel horseId="h1" answerable={false} />);
    await record("t1");   // refused as changed: read again, and that read fails
    expect(await screen.findByTestId("horse-visit-prep-stale")).toBeInTheDocument();
    await record("t3");
    await waitFor(() => expect(screen.getByTestId("horse-visit-prep-task-vp1-t3")).toHaveTextContent("Done, recorded"));
    await settle();
    expect(reads()).toBe(2);
  });
});

// The operation context changes on a switch of person, barn or role, or when recovery seals the page; a change of role
// or a seal leaves the panel mounted, so a save that lands afterwards must not be applied.
describe("after the person or barn on screen changes", () => {
  const firstCapture = mockContext.capture;
  afterEach(() => { mockContext.capture = firstCapture; activeBarn.clear(); });

  test("a record the server answers after the context changed is not applied and the form stays open", async () => {
    let live = true;
    mockContext.capture = () => () => live;
    serveLists([list()]);
    let answer;
    api.post.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    render(<HorseVisitPrepPanel horseId="h1" />);
    fireEvent.click(await screen.findByTestId("horse-visit-prep-record-vp1-t1-open"));
    const form = screen.getByTestId("horse-visit-prep-record-vp1-t1");
    fireEvent.click(within(form).getByLabelText("Done"));
    fireEvent.click(within(form).getByTestId("horse-visit-prep-record-vp1-t1-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    live = false;
    const after = list({ tasks: [{ ...list().tasks[0], outcome: "done", recorded_by: "u1", recorded_at: "2026-12-14T07:05:00+00:00" }, list().tasks[1]] });
    await act(async () => { answer({ data: after }); });
    await settle();
    expect(screen.getByTestId("horse-visit-prep-task-vp1-t1")).not.toHaveTextContent("Done, recorded");
    expect(screen.getByTestId("horse-visit-prep-record-vp1-t1")).toBeInTheDocument();
    expect(reads()).toBe(1);
  });

  test("a different person, or a different barn, gets the panel read afresh", async () => {
    serveLists([list()]);
    const { rerender } = render(<HorseVisitPrepPanel horseId="h1" />);
    await screen.findByTestId("horse-visit-prep");
    expect(reads()).toBe(1);
    mockUser = { id: "u2", role: "groom", barn_id: "b1" };
    rerender(<HorseVisitPrepPanel horseId="h1" />);
    await waitFor(() => expect(reads()).toBe(2));
    api.get.mockImplementation(() => Promise.reject(refused(404, "Horse not found")));   // the horse is not in the other barn
    act(() => activeBarn.set("b2"));
    rerender(<HorseVisitPrepPanel horseId="h1" />);
    await waitFor(() => expect(reads()).toBe(3));
  });
});
