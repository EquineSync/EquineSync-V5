// R006/R007 through the Training Log's existing dated work queue.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

const day = "2030-01-09";
const completed = {
  id: "work-a", horse_id: "horse-a", enrollment_id: "enr-a", program_id: "program-a",
  trainer_user_id: "coach", date: day, slot: 1, state: "completed", planned_category: "ride", version: 3,
  suggested_update: day + ": ride 20 min.",
  completion: { performer_user_id: "coach", recorded_by_user_id: "coach", segments: [{ category: "ride", measured_minutes: 20 }],
    notes: "Private session note.", notes_pending: false, brief_update: null },
};
const text = "Worked on transitions.";
const decision = { state: "accepted", text, decided_by_user_id: "coach", decided_at: day + "T12:00:00Z",
  published: false, stale: false };
const workPath = "/training-work/" + completed.id;
const publishPath = workPath + "/owner-update";
const owner = { user_id: "reader", name: "Chris" };
const preview = { work_id: completed.id, date: day, text, audience: [owner], preview_version: "approved-digest",
  in_app_audience: { owners: [owner], wards: [], reader_count: 1 }, cadence: "weekly", will_send_notice: false };
const receipt = { id: "tou-work-a", work_id: completed.id, horse_id: completed.horse_id, date: day, text,
  revision: 1, corrected: false, changed_since_shared: false, published_at: day + "T12:02:00Z", cadence: "weekly",
  preview_version: preview.preview_version, published_by_user_id: "coach", audience_user_ids: ["reader"],
  delivery: { state: "published", visible_in_app: true, notice: "not_sent" } };

test("R006 an edited private brief on selected work publishes once on deliberate confirmation and focuses its in-app receipt", async () => {
  let current = completed;
  let confirm;
  const writes = () => api.post.mock.calls.filter(([url]) => url === publishPath);
  api.get.mockImplementation(async url => {
    if (url === "/training-programs") return { data: { items: [] } };
    if (url === "/training/loggable-horses") return { data: { date: day, restricted: false, horse_ids: null } };
    if (url === "/horses") return { data: [{ id: completed.horse_id, name: "Comet" }] };
    if (url === "/training-work/queue") return { data: {
      date: day, open: [], outside_enrollment: [], settled_for_this_day: [current], truncated: false,
    } };
    if (url === publishPath + "/preview") return { data: preview };
    return { data: [] };
  });
  api.post.mockImplementation(async (url, body) => {
    if (url === workPath + "/brief-update") {
      current = { ...completed, version: 4, completion: { ...completed.completion, brief_update: { ...decision, text: body.text } } };
      return { data: current };
    }
    if (url === publishPath) return new Promise(resolve => { confirm = resolve; });
    throw new Error("Unexpected write");
  });
  render(<MemoryRouter><Training /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Training work" }));
  fireEvent.click(await screen.findByRole("button", { name: /review session/i }));
  fireEvent.change(screen.getByRole("textbox", { name: "Brief update text" }), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Accept brief update" }));
  expect(await screen.findByText("Brief update accepted.")).toBeVisible();
  expect(writes()).toHaveLength(0);
  const show = screen.queryByRole("button", { name: /preview.*update/i });
  expect(show).not.toBeNull();
  fireEvent.click(show);
  const previewRegion = await screen.findByRole("region", { name: /selected update preview/i });
  expect(await within(previewRegion).findByText(text)).toBeVisible();
  expect(previewRegion).not.toHaveTextContent(completed.completion.notes);
  expect(writes()).toHaveLength(0);
  const publish = within(previewRegion).getByRole("button", { name: /publish.*update/i });
  fireEvent.click(publish);
  fireEvent.click(publish);
  expect(writes()).toHaveLength(1);
  expect(screen.queryAllByRole("status").filter(node => /\bpublished\b/i.test(node.textContent))).toHaveLength(0);
  const [, body, config] = writes()[0];
  expect(body).toEqual({ preview_version: preview.preview_version, request_id: expect.any(String) });
  expect(config).toMatchObject({ _expectedUser: "coach", _expectedBarn: "barn" });
  current = { ...current, completion: { ...current.completion, brief_update: {
    ...current.completion.brief_update, published: true, published_update_id: receipt.id,
  } } };
  await act(async () => confirm({ data: receipt }));
  await waitFor(() => {
    const result = screen.getAllByRole("status").find(node => /published/i.test(node.textContent));
    expect(result).toHaveFocus();
  });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Preview owner update" })).toBeNull());
  expect(screen.getByText("Update published in EquineSync.")).toHaveFocus();
  expect(document.activeElement).not.toHaveTextContent(/queued|delivered|read by/i);
  expect(writes()).toHaveLength(1);
});

test("R006 a selected work notes save preserves exact retry of its unconfirmed publication", async () => {
  let current = { ...completed, completion: { ...completed.completion,
    notes: null, notes_pending: true, brief_update: decision } };
  api.get.mockImplementation(async url => {
    if (url === "/training-programs") return { data: { items: [] } };
    if (url === "/training/loggable-horses") return { data: { date: day, restricted: false, horse_ids: null } };
    if (url === "/horses") return { data: [{ id: current.horse_id, name: "Comet" }] };
    if (url === "/training-work/queue") return { data: { date: day, open: [], settled_for_this_day: [current],
      outside_enrollment: [], truncated: false } };
    if (url === publishPath + "/preview") return { data: preview };
    return { data: [] };
  });
  api.post.mockReset().mockImplementationOnce(async () => {
    // Publication commits its marker, without advancing the version used by the notes command.
    current = { ...current, completion: { ...current.completion, brief_update: {
      ...decision, published: true, published_update_id: receipt.id,
    } } };
    return Promise.reject({ response: { status: 503 } });
  }).mockResolvedValueOnce({ data: receipt });
  api.put.mockReset().mockImplementationOnce(async (_url, body) => {
    current = { ...current, version: current.version + 1, completion: { ...current.completion,
      notes: body.notes, notes_pending: false } };
    return { data: current };
  });

  render(<MemoryRouter><Training /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Training work" }));
  fireEvent.click(await screen.findByRole("button", { name: /review session/i }));
  fireEvent.click(screen.getByRole("button", { name: "Preview owner update" }));
  fireEvent.click(await screen.findByRole("button", { name: "Publish update" }));
  expect(await screen.findByRole("button", { name: "Retry publication" })).toBeEnabled();
  const note = "Private notes added afterwards.";
  fireEvent.change(screen.getByRole("textbox", { name: "Session notes" }), { target: { value: note } });
  fireEvent.click(screen.getByRole("button", { name: "Save notes" }));
  expect(await screen.findByText("Session notes saved.")).toBeVisible();
  expect(screen.getByText(note)).toBeVisible();
  expect(api.put).toHaveBeenCalledWith(workPath + "/notes", { version: completed.version, request_id: expect.any(String), notes: note },
    expect.objectContaining({ _expectedUser: "coach", _expectedBarn: "barn" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  const retry = screen.queryByRole("button", { name: "Retry publication" });
  expect(retry).not.toBeNull();
  expect(retry).toBeEnabled();
  fireEvent.click(retry);
  expect(await screen.findByText("Update published in EquineSync.")).toHaveFocus();
  const [first, replay] = api.post.mock.calls;
  expect(first).toEqual([publishPath, { preview_version: preview.preview_version, request_id: expect.any(String) },
    expect.objectContaining({ _expectedUser: "coach", _expectedBarn: "barn" })]);
  expect(replay).toEqual(first);
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.put).toHaveBeenCalledTimes(1);
});
