// FF-13-R003–R005 through Training Sessions, with the server's day and role-scoped reads.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import Training from "./Training";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: s => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/TrainingLogDraft", () => () => null);
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));

const day = "2030-01-09";
const earlier = "2030-01-06";
const workRow = { id: "work1", version: 3, horse_id: "h1", trainer_user_id: "tr1", date: earlier,
  slot: 2, planned_category: "ride" };
const openRow = { ...workRow, state: "open", carried_from_earlier_day: true };
const completed = { ...workRow, state: "completed", version: 4, suggested_update: earlier + ": lunge 15 min, hand walk.",
  staff_attribution: { performer_name: "Robin", recorder_name: "Avery" },
  completion: { performer_user_id: "tr2", recorded_by_user_id: "tr1", segments: [{ category: "lunge", measured_minutes: 15 }, { category: "hand_walk", measured_minutes: null }],
    notes: null, notes_pending: true, brief_update: null } };
const coach = { role: "trainer", id: "tr1", barn_id: "barn1", full_name: "Avery" };
const bound = { _expectedUser: "tr1", _expectedBarn: "barn1" };
const empty = { date: day, open: [], outside_enrollment: [], settled_for_this_day: [], truncated: false };
const denied = status => Promise.reject({ response: { status, data: { detail: "private information" } } });
const ok = data => Promise.resolve({ data });
const click = name => fireEvent.click(screen.getByRole("button", { name }));
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
function setup(queue = () => ok(empty), programs = () => ok({ items: [] }), user = coach, renderOptions,
  horses = [{ id: "h1", name: "Comet" }]) {
  useAuth.mockReturnValue({ user });
  api.get.mockImplementation((url, config) => {
    if (url === "/training-programs") return programs();
    if (url === "/training/loggable-horses") return ok({ date: day, restricted: false, horse_ids: null });
    if (url === "/training-work/queue") return queue(config.params.date);
    if (url === "/horses") return ok(horses);
    if (url === "/training-work/work1/performer-options") return ok({
      items: [{ id: "tr1", full_name: "Avery" }, { id: "tr2", full_name: "Robin" }], next_cursor: null,
    });
    if (url === "/trainer/directory") return ok({ items: [{ id: "tr1", full_name: "Avery" }, { id: "tr2", full_name: "Robin" }] });
    return ok([]);
  });
  return render(<MemoryRouter><Training /></MemoryRouter>, renderOptions);
}
async function openQueue() {
  const entry = await screen.findByRole("button", { name: "Training work" });
  await act(async () => { fireEvent.click(entry); });
}
async function seeCompleted(renderOptions) {
  setup(d => ok({ ...empty, date: d, settled_for_this_day: d === earlier ? [completed] : [] }), undefined, coach, renderOptions);
  await openQueue();
  change("Review day", earlier);
  const session = await screen.findByRole("button", { name: /Review session/ });
  await act(async () => { fireEvent.click(session); });
}
beforeEach(() => jest.resetAllMocks());

test("R003 staff enter the queue from Training and read the barn day and earlier unresolved work with its original day", async () => {
  setup(() => ok({ ...empty, open: [openRow, { ...openRow, id: "w2", date: day, carried_from_earlier_day: false }],
    outside_enrollment: [{ ...openRow, id: "w3" }], truncated: true }));
  await openQueue();
  const past = await screen.findByRole("region", { name: "Earlier open work" });
  expect(past).toHaveTextContent(earlier);
  expect(past).toHaveTextContent("Comet");
  expect(within(past).getByText("Open")).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Open work for this day" })).toHaveTextContent(day);
  expect(screen.getByRole("region", { name: "Outside the enrollment period" })).not.toHaveTextContent("Record completion");
  expect(screen.getByText(/queue is limited/i)).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/training-work/queue", { ...bound, params: { date: day } });
  expect(screen.queryByText(/^missed$/i)).toBeNull();
});

test("R003 the dated queue distinguishes same-named horses and opens the selected work record", async () => {
  const first = { ...openRow, enrollment_id: "enr1", date: day, carried_from_earlier_day: false };
  const second = { ...first, id: "work2", horse_id: "h2", enrollment_id: "enr2" };
  const unique = { ...first, id: "work3", horse_id: "h3", enrollment_id: "enr3" };
  setup(date => ok({ ...empty, date, open: date === day ? [first, second, unique] : [] }),
    undefined, coach, undefined, [{ id: "h1", name: "Comet" }, { id: "h2", name: "Comet" }, { id: "h3", name: "Juniper" }]);
  const defaultRead = api.get.getMockImplementation();
  const selectedPath = "/training-work/work2/performer-options";
  api.get.mockImplementation((url, config) => url === selectedPath
    ? ok({ items: [{ id: "guest", full_name: "Visiting Groom" }], next_cursor: null })
    : defaultRead(url, config));

  await openQueue();
  const queue = within(await screen.findByRole("region", { name: "Open work for this day" }));
  expect(screen.getByLabelText("Review day")).toHaveValue(day);
  expect(queue.getByText("Juniper", { exact: true })).toBeVisible();
  expect(queue.getByRole("button", { name: `Record completion for Juniper, ${day}, slot 2`, exact: true })).toBeVisible();

  expect(queue.queryAllByText(/^(?=.*Comet)(?=.*\bh[12]\b)/)).toHaveLength(2);
  const firstAction = /^(?=.*Record completion)(?=.*Comet)(?=.*\bh1\b)/i;
  const secondAction = /^(?=.*Record completion)(?=.*Comet)(?=.*\bh2\b)/i;
  expect(queue.queryAllByRole("button", { name: firstAction })).toHaveLength(1);
  expect(queue.queryAllByRole("button", { name: secondAction })).toHaveLength(1);
  const selected = queue.getByText(/^(?=.*Comet)(?=.*\bh2\b)/).closest("li");
  const completion = within(selected).getByRole("button", { name: secondAction });
  expect(completion).toHaveAccessibleName(new RegExp(day));
  expect(completion).toHaveAccessibleName(/slot 2/i);
  fireEvent.click(completion);

  const session = within(await screen.findByRole("region", { name: "Training session" }));
  expect(await session.findByRole("option", { name: "Visiting Groom" })).toBeVisible();
  expect(api.get.mock.calls.filter(([path]) => path.endsWith("/performer-options"))).toEqual([[selectedPath, bound]]);
  expect(api.post).not.toHaveBeenCalled();
});

test("R003 concurrent programs for the same horse have distinct dated choices and retain context in detail", async () => {
  const first = { ...openRow, date: day, carried_from_earlier_day: false, program_id: "program-flatwork",
    enrollment_id: "enrollment-flatwork", completion: null, exception: null, corrections: [], goal_links: [],
    goal_link_history: [], created_at: earlier + "T12:00:00Z", created_by_user_id: coach.id };
  const second = { ...first, id: "work2", program_id: "program-groundwork", enrollment_id: "enrollment-groundwork" };
  const unique = { ...first, id: "work3", slot: 3 };
  setup(date => ok({ ...empty, date, open: date === day ? [first, second, unique] : [] }));
  const selectedPath = "/training-work/work2/performer-options";
  const ordinaryRead = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => url === selectedPath
    ? ok({ items: [{ id: "groom-2", full_name: "Visiting Groom" }], next_cursor: null })
    : ordinaryRead(url, config));

  await openQueue();
  const queue = () => within(screen.getByRole("region", { name: "Open work for this day" }));
  expect(screen.getByLabelText("Review day")).toHaveValue(day);
  expect(queue().getByRole("button", { name: `Record completion for Comet, ${day}, slot 3`, exact: true })).toBeVisible();
  const contextualRows = queue().getAllByRole("listitem").filter(row =>
    within(row).queryAllByText(/\b(?:program|enrollment)-(?:flatwork|groundwork)\b/i).length > 0);
  expect(contextualRows).toHaveLength(2);

  const action = context => new RegExp(`^(?=.*Record completion)(?=.*Comet)(?=.*${day})(?=.*slot 2)(?=.*${context.source})`, "i");
  const flatwork = /\b(?:program|enrollment)-flatwork\b/;
  const groundwork = /\b(?:program|enrollment)-groundwork\b/;
  function groundworkChoice() {
    const row = queue().getAllByText(groundwork)[0].closest("li");
    return within(row).getByRole("button", { name: action(groundwork) });
  }
  expect(queue().getByRole("button", { name: action(flatwork) })).toBeVisible();
  const readsBeforeSelection = api.get.mock.calls.length;
  fireEvent.click(groundworkChoice());

  const session = within(await screen.findByRole("region", { name: "Training session" }));
  expect(session.getByRole("heading", { name: /Comet/ })).toHaveFocus();
  expect(session.getAllByText(groundwork)[0]).toBeVisible();
  expect(session.queryAllByText(flatwork)).toHaveLength(0);
  expect(await session.findByRole("option", { name: "Visiting Groom" })).toBeVisible();
  expect(api.get.mock.calls.slice(readsBeforeSelection)).toEqual([[selectedPath, bound]]);

  fireEvent.click(session.getByRole("button", { name: "Return to queue" }));
  await waitFor(() => expect(screen.getByRole("heading", { name: "Training work" })).toHaveFocus());
  expect(screen.getByLabelText("Review day")).toHaveValue(day);
  expect(queue().getByRole("button", { name: action(flatwork) })).toBeVisible();
  expect(groundworkChoice()).toBeVisible();
  expect(screen.queryByRole("region", { name: "Training session" })).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([path]) => path === "/training-work/queue")).toEqual([
    ["/training-work/queue", { ...bound, params: { date: day } }],
    ["/training-work/queue", { ...bound, params: { date: day } }],
  ]);
  expect(api.post).not.toHaveBeenCalled();
  expect(api.put).not.toHaveBeenCalled();
});

test.each([
  ["a complete queue with a same-named horse elsewhere in the directory", false, [{ id: "h2", name: "Comet" }]],
  ["a limited queue without a known name collision", true, []],
])("R003 %s identifies the horse and its open and settled enrollments", async (_case, truncated, otherHorses) => {
  const first = { ...openRow, date: day, carried_from_earlier_day: false,
    enrollment_id: "enrollment-flatwork", program_id: "program-flatwork" };
  const settled = { ...completed, id: "work2", date: day,
    enrollment_id: "enrollment-groundwork", program_id: "program-groundwork",
    suggested_update: day + ": lunge 15 min, hand walk." };
  setup(date => ok({ ...empty, date, open: date === day ? [first] : [],
    settled_for_this_day: date === day ? [settled] : [], truncated }),
    undefined, coach, undefined, [{ id: "h1", name: "Comet" }, ...otherHorses]);

  await openQueue();
  const current = within(screen.getByRole("region", { name: "Open work for this day" }));
  const finished = within(screen.getByRole("region", { name: "Settled for this day" }));
  const horse = /Comet.*\bh1\b/;
  expect(current.queryByText(horse)).toBeVisible();
  expect(finished.getByText(horse)).toBeVisible();
  expect(current.getByText(/\benrollment-flatwork\b/)).toBeVisible();
  expect(finished.getByText(/\benrollment-groundwork\b/)).toBeVisible();
  const record = current.getByRole("button", { name: /Record completion.*Comet.*\bh1\b.*enrollment-flatwork/i });
  const review = finished.getByRole("button", { name: /Review session.*Comet.*\bh1\b.*enrollment-groundwork/i });
  for (const action of [record, review]) {
    expect(action).toHaveAccessibleName(new RegExp(day));
    expect(action).toHaveAccessibleName(/slot 2/i);
  }

  await act(async () => { fireEvent.click(record); });
  const session = () => within(screen.getByRole("region", { name: "Training session" }));
  expect(session().getByText(/\benrollment-flatwork\b/)).toBeVisible();
  expect(api.get.mock.calls.filter(([path]) => path.endsWith("/performer-options")))
    .toEqual([["/training-work/work1/performer-options", bound]]);
  click("Return to queue");
  const reopen = await screen.findByRole("button", { name: /Review session.*enrollment-groundwork/i });
  await act(async () => { fireEvent.click(reopen); });
  expect(session().getByText(/\benrollment-groundwork\b/)).toBeVisible();
  expect(session().getByText("Lunge · 15 min")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  expect(api.put).not.toHaveBeenCalled();
});

test("R003 a limited queue identifies the returned enrollment when its sibling is omitted", async () => {
  const returned = { ...openRow, date: day, carried_from_earlier_day: false,
    enrollment_id: "enrollment-flatwork", program_id: "program-flatwork" };
  const omitted = { ...returned, id: "work2", enrollment_id: "enrollment-groundwork", program_id: "program-groundwork" };
  setup(() => ok({ ...empty, open: [returned], truncated: true }));

  await openQueue();
  expect(screen.getByText(/queue is limited/i)).toBeVisible();
  const queue = within(screen.getByRole("region", { name: "Open work for this day" }));
  const enrollment = new RegExp(returned.enrollment_id);
  expect(queue.queryByText(enrollment)).toBeVisible();
  const actionName = new RegExp(`Record completion.*Comet.*${day}.*slot 2.*${returned.enrollment_id}`, "i");
  const action = queue.getByRole("button", { name: actionName });
  expect(queue.getAllByRole("button")).toEqual([action]);
  const omittedIdentity = new RegExp(`\\b(?:${omitted.id}|${omitted.enrollment_id})\\b`);
  expect(screen.queryByText(omittedIdentity)).not.toBeInTheDocument();

  await act(async () => { fireEvent.click(action); });
  const session = within(screen.getByRole("region", { name: "Training session" }));
  expect(session.getByText(enrollment)).toBeVisible();
  expect(screen.queryByText(omittedIdentity)).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([path]) => path.endsWith("/performer-options")))
    .toEqual([[`/training-work/${returned.id}/performer-options`, bound]]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([["pending", 500], ["awaiting retry", 500], ["refused", 403], ["signed out", 401]])(
  "R003 a queue reread after planning keeps the next plan gated when %s", async (phase, status) => {
    let failRefresh;
    const refresh = new Promise((_resolve, reject) => { failRefresh = reject; });
    const enrollment = { id: "enrollment-1", horse_id: "h1", horse_name: "Comet",
      label: "Flatwork", effective_from: day, effective_to: null };
    const planned = [];
    const queue = jest.fn(date => ok({ ...empty, date, open: [...planned] }))
      .mockImplementationOnce(() => ok(empty))
      .mockImplementationOnce(() => refresh);
    setup(queue);
    const ordinaryRead = api.get.getMockImplementation();
    api.get.mockImplementation((url, config) => url === "/training-work/planning-options"
      ? ok({ items: [enrollment], next_cursor: null }) : ordinaryRead(url, config));
    api.post.mockImplementation((_path, fields) => {
      const row = { ...openRow, id: `work-${fields.slot}`, enrollment_id: enrollment.id, date: fields.date,
        slot: fields.slot, planned_category: fields.planned_category, carried_from_earlier_day: false };
      planned.push(row);
      return ok({ items: [row], created_dates: [row.date] });
    });

    await openQueue();
    click("Plan day-assigned work");
    await screen.findByRole("option", { name: "Comet" });
    change("Horse", "h1");
    change("Enrollment", enrollment.id);
    change("Planned activity", "lunge");
    const submit = () => screen.getByRole("button", { name: "Plan work" });
    await act(async () => { fireEvent.click(submit()); });
    expect(queue.mock.calls).toEqual([[day], [day]]);
    expect(screen.getByText("Loading training work…")).toBeVisible();
    const confirmation = `Work planned for ${day}.`;
    expect(screen.getByText(confirmation)).toBeVisible();
    expect(api.post).toHaveBeenCalledTimes(1);

    if (status === 500) {
      const tryAnotherPlan = async () => {
        const button = submit();
        await act(async () => {
          fireEvent.click(button);
          fireEvent.submit(button.closest("form"));
        });
      };
      if (phase === "pending") {
        change("Session slot", "2");
        await tryAnotherPlan();
        expect(api.post).toHaveBeenCalledTimes(1);
        expect(submit()).toBeDisabled();
      }

      await act(async () => { failRefresh({ response: { status } }); });
      expect(screen.getByText("Training work could not be loaded.")).toBeVisible();
      if (phase === "awaiting retry") {
        expect(screen.getByText(confirmation)).toBeVisible();
        change("Session slot", "2");
        await tryAnotherPlan();
        expect(api.post).toHaveBeenCalledTimes(1);
        expect(submit()).toBeDisabled();
      }
      await act(async () => { click("Try again"); });
      expect(queue.mock.calls).toEqual([[day], [day], [day]]);
      expect(submit()).toBeEnabled();
      change("Session slot", "2");
      await act(async () => { fireEvent.click(submit()); });
      expect(api.post.mock.calls.map(([url, fields, config]) => [url, fields.slot, fields.date, config])).toEqual(
        [1, 2].map(slot => [`/training-enrollments/${enrollment.id}/work`, slot, day, bound]),
      );
      expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
      return;
    }

    await act(async () => { failRefresh({ response: { status } }); });
    if (status === 401) expect(screen.getByRole("link", { name: "Sign in again" })).toBeVisible();
    else expect(screen.getByText("Training work is unavailable.")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Plan day-assigned work" })).not.toBeInTheDocument();
    expect(screen.queryByText(confirmation)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
  },
);

test("R003 a pending read says loading and an answered empty queue names the work day", async () => {
  let answer;
  setup(() => new Promise(resolve => { answer = resolve; }));
  await openQueue();
  expect(await screen.findByText("Loading training work…")).toBeVisible();
  await waitFor(() => expect(answer).toBeDefined());
  expect(screen.queryByText(/No open work/)).toBeNull();
  await act(async () => answer({ data: empty }));
  expect(await screen.findByText("No open work for this day.")).toBeVisible();
});

test.each([403, 404])("R003 programs refused or switched off (%i) offers no entry", async status => {
  setup(undefined, () => denied(status));
  await act(async () => {});
  expect(api.get).toHaveBeenCalledWith("/training-programs", bound);
  expect(screen.queryByRole("button", { name: "Training work" })).toBeNull();
  expect(api.get.mock.calls.some(([url]) => url === "/training-work/queue")).toBe(false);
});
test.each(["barn_owner", "rider", "guardian", "groom"])("R003 the %s role sees no work entry and makes no program probe", async role => {
  setup(undefined, undefined, { ...coach, role });
  await act(async () => {});
  expect(api.get.mock.calls.some(([url]) => url === "/training-programs")).toBe(false);
  expect(screen.queryByRole("button", { name: "Training work" })).toBeNull();
});

test("R003 a failed read can be retried and cannot appear empty", async () => {
  setup(jest.fn().mockImplementationOnce(() => denied(500)).mockImplementation(() => ok(empty)));
  await openQueue();
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByText("No open work for this day.")).toBeVisible();
});
test.each([[401, "Sign in again"], [403, "Training work is unavailable."], [404, "Training work is unavailable."]])(
  "R003 changing days clears the old queue on %i and says a neutral outcome", async (status, message) => {
    setup(d => d === day ? ok({ ...empty, open: [openRow] }) : denied(status));
    await openQueue();
    await screen.findByRole("button", { name: /Record completion/ });
    change("Review day", earlier);
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.queryByText("Slot 2")).toBeNull();
    expect(screen.queryByRole("button", { name: /Record completion/ })).toBeNull();
    expect(screen.queryByText("private information")).toBeNull();
  }
);

test("R004 records the actual performer and segments on the identified horse, occurrence and date, with optional measured minutes", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  setup(() => ok({ ...empty, open: [openRow] }));
  await openQueue();
  fireEvent.click(await screen.findByRole("button", { name: /Record completion/ }));
  expect(await screen.findByRole("option", { name: "Robin" })).toBeInTheDocument();
  expect(screen.getByLabelText("Actual activity 1")).toHaveValue("");
  change("Actual performer", "tr2");
  change("Actual activity 1", "lunge");
  change("Measured minutes 1 (optional)", "15");
  click("Add segment");
  change("Actual activity 2", "hand_walk");
  click("Save completion");
  expect(screen.getByRole("button", { name: "Save completion" })).toBeDisabled();
  click("Save completion");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/training-work/work1/complete", {
    request_id: expect.any(String), version: 3, performer_user_id: "tr2",
    segments: [{ category: "lunge", measured_minutes: 15 }, { category: "hand_walk" }],
  }, bound);
  await act(async () => finish({ data: completed }));
  expect(await screen.findByText("Completion saved.")).toHaveFocus();
  expect(screen.getByText("Notes pending")).toBeVisible();
  expect(screen.getByText("Recorded performer · Robin")).toBeVisible();
  expect(screen.getByText("Lunge · 15 min")).toBeVisible();
  expect(screen.getByText("Hand walk", { selector: "li" })).toBeVisible();
  expect(screen.getByText(/Planned activity.*Ride/)).toBeVisible();
  expect(screen.getByText("Comet", { selector: "h3" })).toBeVisible();
});
test("R005 later notes update the same session and use its latest version", async () => {
  await seeCompleted();
  change("Session notes", "Settled into the exercise.");
  api.put.mockResolvedValue({ data: { ...completed, version: 5, completion: { ...completed.completion, notes_pending: false, notes: "Settled into the exercise." } } });
  click("Save notes");
  expect(await screen.findByText("Session notes saved.")).toHaveFocus();
  expect(api.put).toHaveBeenCalledWith("/training-work/work1/notes", { request_id: expect.any(String), version: 4, notes: "Settled into the exercise." }, bound);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Save notes" })).toBeNull();
});

test.each([["Accept brief update", "accept"], ["Decline brief update", "decline"]])(
  "R005 %s is an explicit decision on the suggestion and leaves owner publication separate", async (button, decision) => {
    await seeCompleted();
    const state = decision === "accept" ? "accepted" : "declined";
    expect(screen.getByLabelText("Brief update text")).toHaveValue(completed.suggested_update);
    change("Brief update text", "Worked quietly.");
    api.post.mockResolvedValue({ data: { ...completed, version: 5, completion: { ...completed.completion, brief_update: { state, text: decision === "accept" ? "Worked quietly." : null, published: false, stale: false } } } });
    click(button);
    expect(await screen.findByText("Brief update " + state + ".")).toHaveFocus();
    expect(api.post).toHaveBeenCalledWith("/training-work/work1/brief-update",
      { version: 4, request_id: expect.any(String), decision, ...(decision === "accept" ? { text: "Worked quietly." } : {}) }, bound);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/^sent$|^published$/i)).toBeNull();
  }
);
test("R005 an ended sign-in after a write clears the session and its draft", async () => {
  await seeCompleted();
  change("Session notes", "Private draft");
  api.put.mockImplementation(() => denied(401));
  click("Save notes");
  expect(await screen.findByRole("link", { name: "Sign in again" })).toBeVisible();
  expect(screen.queryByDisplayValue("Private draft")).toBeNull();
  expect(screen.queryByLabelText("Brief update text")).toBeNull();
});

test("R005 a duplicate click is held and an uncertain notes save retries with the same id", async () => {
  let fail;
  api.put.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }))
    .mockResolvedValueOnce({ data: { ...completed, version: 5, completion: { ...completed.completion, notes_pending: false, notes: "One entry." } } });
  await seeCompleted();
  change("Session notes", "One entry.");
  click("Save notes");
  expect(screen.getByRole("button", { name: "Close training work" })).toBeDisabled();
  expect(screen.getByLabelText("Review day")).toBeDisabled();
  click("Save notes");
  expect(api.put).toHaveBeenCalledTimes(1);
  await act(async () => fail(new Error("Connection closed")));
  expect(await screen.findByText("The save could not be confirmed. Try again.")).toHaveFocus();
  click("Save notes");
  expect(await screen.findByText("Session notes saved.")).toHaveFocus();
  expect(api.put.mock.calls[0]).toEqual(api.put.mock.calls[1]);
});

test("R005 a conflicting save keeps the other person's version and requires another queue read", async () => {
  api.put.mockImplementationOnce(() => denied(409));
  await seeCompleted();
  change("Session notes", "One entry.");
  click("Save notes");
  expect(await screen.findByText(/session changed/i)).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Save notes" })).toBeNull();
  click("Return to queue");
  expect(await screen.findByRole("button", { name: /Review session/ })).toBeVisible();
  expect(api.get.mock.calls.filter(([url, config]) => url === "/training-work/queue" && config.params.date === earlier)).toHaveLength(2);
});

test("R005 a malformed write receipt cannot announce notes saved", async () => {
  api.put.mockResolvedValue({ data: { ...completed, version: 5 } });
  await seeCompleted();
  change("Session notes", "Needs confirmation");
  click("Save notes");
  expect(await screen.findByText("The save could not be confirmed. Try again.")).toHaveFocus();
  expect(screen.getByDisplayValue("Needs confirmation")).toBeVisible();
});

test("R003 an invalid or out-of-order queue never replaces the day being reviewed", async () => {
  let finish;
  const late = () => new Promise(resolve => { finish = resolve; });
  setup(d => d === day ? late() : ok({ date: earlier, open: [], outside_enrollment: [], settled_for_this_day: null }));
  await openQueue();
  await waitFor(() => expect(finish).toBeDefined());
  change("Review day", earlier);
  expect(await screen.findByText("Training work could not be loaded.")).toBeVisible();
  await act(async () => finish({ data: { ...empty, open: [openRow] } }));
  expect(screen.queryByRole("button", { name: /Record completion/ })).toBeNull();
  expect(screen.queryByText("No open work for this day.")).toBeNull();
});

test("R003 a truncated queue cannot certify an empty day", async () => {
  setup(() => ok({ ...empty, truncated: true, open: [openRow] }));
  await openQueue();
  const region = await screen.findByRole("region", { name: "Open work for this day" });
  expect(region).toHaveTextContent("No items shown in this part of the limited queue.");
  expect(region).not.toHaveTextContent("No open work for this day.");
});

test("R003 a malformed work item offers a retry instead of rendering a partial queue", async () => {
  setup(() => ok({ ...empty, open: [{ id: "broken" }] }));
  await openQueue();
  expect(await screen.findByRole("button", { name: "Try again" })).toBeVisible();
  expect(screen.queryByRole("button", { name: /Record completion/ })).toBeNull();
});

test("R003 the planner opens from the queue and only offers horses with returned planning options", async () => {
  setup();
  const otherRead = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => url === "/training-work/planning-options"
    ? ok({ items: [], next_cursor: null }) : otherRead(url, config));
  await openQueue();
  click("Plan day-assigned work");
  expect(await screen.findByText("No horses are available to plan work.")).toBeVisible();
  expect(screen.queryByRole("option", { name: "Comet" })).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/training-work/planning-options", bound);
});

test("R003 a response from a previous barn cannot expose the earlier queue or a write control", async () => {
  let finish;
  const page = setup(() => new Promise(resolve => { finish = resolve; }));
  await openQueue();
  await waitFor(() => expect(finish).toBeDefined());
  useAuth.mockReturnValue({ user: { ...coach, barn_id: "second-barn", role: "barn_owner" } });
  page.rerender(<MemoryRouter><Training /></MemoryRouter>);
  await act(async () => finish({ data: { ...empty, open: [openRow] } }));
  expect(screen.queryByRole("button", { name: /Record completion|Training work/ })).toBeNull();
  expect(screen.queryByText(earlier)).toBeNull();
});

test.each([
  ["another category", [{ category: "ride", measured_minutes: null }]],
  ["another measured duration", [{ category: "lunge", measured_minutes: 25 }]],
  ["a malformed segment", [null]],
])("R004 a receipt with %s cannot confirm the submitted actual work", async (_, segments) => {
  setup(() => ok({ ...empty, open: [openRow] }));
  await openQueue();
  fireEvent.click(await screen.findByRole("button", { name: /Record completion/ }));
  await screen.findByRole("option", { name: "Robin" });
  change("Actual performer", "tr2");
  change("Actual activity 1", "lunge");
  api.post.mockResolvedValue({ data: { ...completed, completion: { ...completed.completion, segments } } });
  click("Save completion");
  expect(await screen.findByText("The save could not be confirmed. Try again.")).toHaveFocus();
  expect(screen.queryByText("Completion saved.")).toBeNull();
});

test("R005 staff can read saved session notes after reopening the same completed session", async () => {
  const existing = { ...completed, completion: { ...completed.completion, notes_pending: false, notes: "Practised transitions." } };
  setup(d => ok({ ...empty, date: d, settled_for_this_day: d === earlier ? [existing] : [] }));
  await openQueue();
  change("Review day", earlier);
  const view = await screen.findByRole("button", { name: /Review session/ });
  await act(async () => { fireEvent.click(view); });
  expect(screen.getByText("Practised transitions.")).toBeVisible();
  expect(screen.getByLabelText("Brief update text")).toHaveValue(completed.suggested_update);
});

test("keyboard focus follows the selected session and returns to the refreshed queue", async () => {
  setup(() => ok({ ...empty, open: [openRow] }));
  await openQueue();
  const view = await screen.findByRole("button", { name: /Record completion/ });
  view.focus();
  await act(async () => { fireEvent.click(view); });
  expect(screen.getByRole("heading", { name: "Comet" })).toHaveFocus();
  click("Return to queue");
  await screen.findByRole("button", { name: /Record completion/ });
  expect(screen.getByRole("heading", { name: "Training work" })).toHaveFocus();
});

// A rejected malformed receipt must leave the old session mounted. A boundary
// makes a rendering crash observable as a DOM assertion, including on React 19.
class ReceiptBoundary extends React.Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed ? <p>Session rendering failed.</p> : this.props.children;
  }
}

test.each([
  ["notes", "a null segment", [null]],
  ["notes", "a populated mismatch", [{ category: "ride", measured_minutes: 4 }]],
  ["brief-update", "a null segment", [null]],
  ["brief-update", "a populated mismatch", [{ category: "ride", measured_minutes: 4 }]],
])("R005 %s receipt with %s cannot replace the recorded actual work", async (action, _case, segments) => {
  await seeCompleted({ wrapper: ReceiptBoundary, onCaughtError: () => {} });
  const words = "Practised transitions.";
  const notes = action === "notes";
  const actionFields = notes ? { notes: words, notes_pending: false } :
    { brief_update: { state: "accepted", text: words, published: false, stale: false } };
  api[notes ? "put" : "post"].mockResolvedValue({ data: { ...completed, version: 5,
    completion: { ...completed.completion, ...actionFields, segments } } });
  change(notes ? "Session notes" : "Brief update text", words);
  await act(async () => { click(notes ? "Save notes" : "Accept brief update"); });
  expect(screen.queryByText("The save could not be confirmed. Try again.")).toBeInTheDocument();
  expect(screen.getByText("The save could not be confirmed. Try again.")).toHaveFocus();
  expect(screen.getByText("Lunge · 15 min")).toBeVisible();
  expect(screen.queryByText("Session rendering failed.")).toBeNull();
  expect(screen.queryByText(notes ? "Session notes saved." : "Brief update accepted.")).toBeNull();
});

test("R005 an accepted brief receipt with different wording cannot confirm the chosen update", async () => {
  await seeCompleted();
  change("Brief update text", "Chose these words.");
  api.post.mockResolvedValue({ data: { ...completed, version: 5, completion: { ...completed.completion,
    brief_update: { state: "accepted", text: "Different words.", published: false, stale: false } } } });
  await act(async () => click("Accept brief update"));
  expect(screen.queryByText("The save could not be confirmed. Try again.")).toBeInTheDocument();
  expect(screen.getByDisplayValue("Chose these words.")).toBeVisible();
  expect(screen.queryByText("Brief update accepted.")).toBeNull();
});

test.each([["user", { ...coach, id: "other-trainer" }], ["barn", { ...coach, barn_id: "barn2" }]])(
  "R003 a same-role %s switch clears the selected session and repeats the programs probe", async (_dimension, nextUser) => {
    const session = { ...completed, date: day, suggested_update: day + ": lunge 15 min, hand walk.",
      completion: { ...completed.completion, notes_pending: false, notes: "Previous session notes." } };
    let answer;
    const programs = jest.fn().mockImplementationOnce(() => ok({ items: [] }))
      .mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
    const queue = jest.fn().mockImplementationOnce(() => ok({ ...empty, settled_for_this_day: [session] })).mockImplementation(() => ok(empty));
    const page = setup(queue, programs);
    await openQueue();
    fireEvent.click(await screen.findByRole("button", { name: /Review session/ }));
    expect(await screen.findByText("Previous session notes.")).toBeVisible();
    useAuth.mockReturnValue({ user: nextUser });
    page.rerender(<MemoryRouter><Training /></MemoryRouter>);
    await waitFor(() => expect(programs).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Previous session notes.")).toBeNull();
    expect(screen.queryByRole("button", { name: /training work/i })).toBeNull();
    await act(async () => answer({ data: { items: [] } }));
    await openQueue();
    expect(await screen.findByText("No open work for this day.")).toBeVisible();
    expect(screen.queryByText("Previous session notes.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Accept brief update" })).toBeNull();
  }
);

test("R005 a notes receipt that changes only the performer cannot replace the recorded attribution", async () => {
  await seeCompleted();
  expect(screen.queryByText("Recorded performer · Robin")).toBeVisible();
  change("Session notes", "Kept a steady tempo.");
  api.put.mockResolvedValue({ data: { ...completed, version: 5, completion: { ...completed.completion,
    performer_user_id: "tr1", notes_pending: false, notes: "Kept a steady tempo." } } });
  await act(async () => click("Save notes"));
  expect(screen.queryByText("The save could not be confirmed. Try again.")).toBeInTheDocument();
  expect(screen.getByText("Recorded performer · Robin")).toBeVisible();
  expect(screen.getByDisplayValue("Kept a steady tempo.")).toBeVisible();
  expect(screen.queryByText("Session notes saved.")).toBeNull();
});
