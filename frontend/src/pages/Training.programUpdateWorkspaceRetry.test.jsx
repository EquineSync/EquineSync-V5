// R006. An unresolved publication belongs to this signed-in Training workspace.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Training from "./Training";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({
  user: { id: "coach", role: "trainer", barn_id: "barn", full_name: "Avery" },
}) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, activeBarn: { get: () => "barn" }, track: jest.fn() }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/TrainingLogDraft", () => () => null);

const day = "2030-01-09", earlier = "2030-01-08";
const path = "/training-work/work-a/owner-update";
const decision = { state: "accepted", text: "Steadier transitions.", decided_at: day + "T12:00:00Z",
  decided_by_user_id: "coach", published: false, stale: false };
const owner = { user_id: "reader", name: "Chris" };
const preview = { work_id: "work-a", date: day, brief_decided_at: decision.decided_at, text: decision.text,
  audience: [owner], in_app_audience: { owners: [owner], wards: [], reader_count: 1 },
  preview_version: "accepted-a-digest", cadence: "weekly", will_send_notice: false };
const receipt = { id: "update-a", work_id: "work-a", horse_id: "horse", date: day, text: decision.text,
  revision: 1, corrected: false, changed_since_shared: false, published_at: day + "T12:02:00Z",
  cadence: "weekly", preview_version: preview.preview_version, published_by_user_id: "coach",
  audience_user_ids: ["reader"], delivery: { state: "published", visible_in_app: true, notice: "not_sent" } };

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const button = name => screen.getByRole("button", { name });
const retry = () => screen.queryByRole("button", { name: "Retry publication" });
const openWork = async () => fireEvent.click(await screen.findByRole("button", { name: "Training work" }));
const review = async slot => fireEvent.click(await screen.findByRole("button", { name: `Review session for Comet, ${day}, slot ${slot}` }));
const mount = () => render(<MemoryRouter><Training /></MemoryRouter>);

async function approve() {
  let a = { id: "work-a", enrollment_id: "enrollment", program_id: "program", trainer_user_id: "coach",
    horse_id: "horse", date: day, slot: 1, version: 3, planned_category: "ride", state: "completed",
    completion: { performer_user_id: "coach", recorded_by_user_id: "coach", segments: [{ category: "ride", measured_minutes: 20 }],
      notes: "A's session notes.", notes_pending: false, brief_update: decision } };
  const b = { ...a, id: "work-b", slot: 2, completion: { ...a.completion, notes: "B's session notes.",
    brief_update: { ...decision, text: "Balanced turns." } } };
  const queue = date => ({ data: { date, open: [], outside_enrollment: [], truncated: false,
    settled_for_this_day: date === day ? [a, b] : [] } });
  const lost = deferred();
  let nextRead;
  const datedRead = jest.fn(async ({ params }) => {
    if (!nextRead) return queue(params.date);
    const reply = nextRead;
    nextRead = null;
    return reply.promise;
  });
  api.get.mockReset().mockImplementation(async (url, config) => {
    if (url === "/training-programs") return { data: { items: [] } };
    if (url === "/training/loggable-horses") return { data: { date: day, restricted: false, horse_ids: null } };
    if (url === "/horses") return { data: [{ id: "horse", name: "Comet" }] };
    if (url === "/training-work/queue") return datedRead(config);
    if (url === path + "/preview" && !a.completion.brief_update.published) return { data: preview };
    if (url === path + "/preview") throw { response: { status: 409, data: { detail: { code: "already_published", current: receipt } } } };
    return { data: [] };
  });
  api.post.mockReset().mockImplementationOnce(() => {
    // The server commits. The trainer has not received its command receipt.
    a = { ...a, completion: { ...a.completion, brief_update: {
      ...decision, published: true, published_update_id: receipt.id,
    } } };
    return lost.promise;
  }).mockResolvedValueOnce({ data: receipt });

  const view = mount();
  await openWork();
  await review(1);
  fireEvent.click(button("Preview owner update"));
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  const [approval] = api.post.mock.calls;
  expect(approval).toEqual([path, { request_id: expect.any(String), preview_version: preview.preview_version, goals_shown: true },
    expect.objectContaining({ _expectedUser: "coach", _expectedBarn: "barn" })]);
  return { view, approval, datedRead, queue, lose: () => act(async () => lost.reject({ response: { status: 503 } })),
    holdRead() { nextRead = deferred(); return nextRead; } };
}

function expectHidden() {
  expect(retry()).toBeNull();
  expect(screen.queryByText(/Publication could not be confirmed/)).toBeNull();
  expect(screen.queryByRole("region", { name: "Selected update preview" })).toBeNull();
  expect(screen.queryByText("Update published in EquineSync.")).toBeNull();
}

test.each(["closing Training work", "changing the review day", "reviewing another session"])(
  "R006 recovers only the approved publication after %s and a matching fresh queue read", async movement => {
    const service = await approve();
    let returnToWork;
    if (movement === "closing Training work") {
      fireEvent.click(button("Close training work"));
      await service.lose();
      returnToWork = openWork;
    } else {
      await service.lose();
      expect(await screen.findByRole("button", { name: "Retry publication" })).toBeEnabled();
      fireEvent.click(button("Return to queue"));
      await screen.findByRole("button", { name: /Review session for Comet, .*slot 1/ });
      if (movement === "changing the review day") {
        const setDay = date => fireEvent.change(screen.getByLabelText("Review day"), { target: { value: date } });
        setDay(earlier);
        expect(await screen.findByText("No outcomes recorded for this day.")).toBeVisible();
        expect(service.datedRead).toHaveBeenLastCalledWith(expect.objectContaining({ params: { date: earlier } }));
        returnToWork = () => setDay(day);
      } else {
        await review(2);
        expect(await screen.findByText("B's session notes.")).toBeVisible();
        expect(screen.queryByText(decision.text)).toBeNull();
        returnToWork = () => fireEvent.click(button("Return to queue"));
      }
    }
    expectHidden();
    const count = service.datedRead.mock.calls.length;
    const read = service.holdRead();
    await returnToWork();
    await waitFor(() => expect(service.datedRead.mock.calls.length).toBeGreaterThan(count));
    expect(service.datedRead).toHaveBeenLastCalledWith(expect.objectContaining({
      params: { date: day }, _expectedUser: "coach", _expectedBarn: "barn",
    }));
    expectHidden();
    await act(async () => read.resolve(service.queue(day)));
    expectHidden();
    await review(1);
    expect(screen.queryByText("Update published in EquineSync.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Preview owner update" })).toBeNull();
    expect(api.post.mock.calls).toEqual([service.approval]);
    await waitFor(() => expect(retry()).not.toBeNull());
    expect(retry()).toBeEnabled();
    fireEvent.click(retry());
    expect(api.post.mock.calls).toEqual([service.approval, service.approval]);
    expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  });

test.each([403, 401])("R006 a refused workspace reread (%i) keeps the earlier approval hidden", async status => {
  const service = await approve();
  fireEvent.click(button("Close training work"));
  await service.lose();
  const read = service.holdRead();
  await openWork();
  await screen.findByText("Loading training work…");
  await waitFor(() => expect(service.datedRead).toHaveBeenCalledTimes(2));
  await act(async () => read.reject({ response: { status } }));
  if (status === 401) expect(await screen.findByRole("link", { name: "Sign in again" })).toBeVisible();
  else expect(await screen.findByText("Training work is unavailable.")).toBeVisible();
  expectHidden();
  expect(screen.queryByText(decision.text)).toBeNull();
  expect(api.post.mock.calls).toEqual([service.approval]);
});

test("R006 a new Training workspace cannot recover an earlier workspace's approved command", async () => {
  const service = await approve();
  service.view.unmount();
  await service.lose();
  mount();
  await openWork();
  await review(1);
  expect(await screen.findByText("A's session notes.")).toBeVisible();
  expectHidden();
  expect(screen.queryByRole("button", { name: "Preview owner update" })).toBeNull();
  expect(api.post.mock.calls).toEqual([service.approval]);
});
