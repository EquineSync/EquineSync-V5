// FF-16-R003: the trainer picks what is sent, then edits and confirms; only confirmed items are saved.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import PracticeChecklistDraft from "./PracticeChecklistDraft";

const ROOT = "/ai/summaries/practice-checklist";
const context = { source_version: "c".repeat(64), configured: true, omitted: 0, notice: "A draft for you to edit.", scope: { rider: "the rider" },
  sources: [{ id: "lesson:l1", kind: "lesson", label: "This lesson" }],
  choices: [{ id: "lesson_notes:l1", kind: "lesson_notes", label: "Your notes on this lesson" },
    { id: "lesson_notes:old1", kind: "earlier_lesson_notes", label: "Your notes, 2026-10-26" }] };
const receipt = { job: { id: "job1", status: "draft_ready" }, source_current: true,
  summary: { dropped_uncited_points: 0, left_out_points: 1, points: [
    { text: "Practise two-point at the walk.", sources: [{ id: "lesson:l1", label: "This lesson" }] },
    { text: "Count canter strides.", sources: [{ id: "lesson_notes:l1", label: "Your notes on this lesson" }] }] } };

beforeEach(() => {
  jest.resetAllMocks();
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/context") ? context : receipt }));
  api.post.mockResolvedValue({ data: {} });
});

const open = async () => {
  render(<PracticeChecklistDraft lessonId="l1" riderId="r1" />);
  expect(api.get).not.toHaveBeenCalled(); // nothing is read until the trainer opens it
  fireEvent.click(screen.getByTestId("practice-draft-toggle-l1"));
  await screen.findByTestId("practice-draft-choices");
};
const draftItems = async () => {
  fireEvent.click(await screen.findByTestId("summary-practice-checklist-prepare"));
  fireEvent.click(await screen.findByTestId("summary-practice-checklist-use"));
  await screen.findByTestId("practice-draft-review");
};
const saves = () => api.post.mock.calls.filter(([url]) => url.includes("/practice-items"));

test("only what the trainer picks is asked for and sent", async () => {
  await open();
  fireEvent.click(screen.getByTestId("practice-draft-pick-lesson_notes:l1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`${ROOT}/context`,
    { params: { subject: "l1", selected: ["lesson_notes:l1"] }, paramsSerializer: { indexes: null } }));
  fireEvent.click(await screen.findByTestId("summary-practice-checklist-prepare"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${ROOT}/prepare`, expect.objectContaining({ subject: "l1", selected: ["lesson_notes:l1"] })));
  expect(await screen.findByTestId("summary-practice-checklist-left-out")).toHaveTextContent("1 point(s) left out");
});

test("nothing is saved until the trainer confirms, and what they confirm is their edited text", async () => {
  await open();
  await draftItems();
  expect(screen.getByTestId("practice-draft-review")).toHaveTextContent("with a small note: “AI assisted. Trainer confirmed.”");
  expect(saves()).toHaveLength(0);
  fireEvent.change(screen.getByTestId("practice-draft-text-0"), { target: { value: "Practise two-point for a full lap." } });
  fireEvent.click(screen.getByTestId("practice-draft-keep-1"));
  expect(screen.getByTestId("practice-draft-confirm")).toHaveTextContent("add 1 item");
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByTestId("practice-draft-saved")).toHaveTextContent("1 item added");
  expect(saves()).toHaveLength(1);
  expect(saves()[0][0]).toBe("/riders/r1/practice-items");
  expect(saves()[0][1]).toMatchObject({ text: "Practise two-point for a full lap.", ai_draft: { job_id: "job1", point: 0 } });
});

test("an item keeps its place in the draft after an earlier one was left out", async () => {
  await open();
  await draftItems();
  fireEvent.click(screen.getByTestId("practice-draft-keep-0"));
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  await screen.findByTestId("practice-draft-saved");
  expect(saves()[0][1]).toMatchObject({ text: "Count canter strides.", ai_draft: { point: 1 } });
});

test("after a refusal the saved item is gone from the list and the retry keeps the same request id", async () => {
  await open();
  await draftItems();
  api.post.mockImplementation((url, body) => (body.text.startsWith("Count") && api.post.mock.calls.filter(([, b]) => b.text?.startsWith("Count")).length === 1
    ? Promise.reject({ response: { status: 500, data: { detail: "Try later." } } }) : Promise.resolve({ data: {} })));
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByRole("status")).toHaveTextContent("1 added. An item may have been added. Confirm again to check");
  expect(screen.getByTestId("practice-draft-text-0")).toHaveValue("Count canter strides.");
  expect(screen.queryByTestId("practice-draft-text-1")).toBeNull();
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByTestId("practice-draft-saved")).toHaveTextContent("2 items added");
  const counts = api.post.mock.calls.filter(([, b]) => b.text?.startsWith("Count"));
  expect(counts).toHaveLength(2);
  expect(counts[0][1].request_id).toBe(counts[1][1].request_id);
});

test("an edit after a lost answer keeps the request id, and the trainer is told the first text stands", async () => {
  await open();
  await draftItems();
  fireEvent.click(screen.getByTestId("practice-draft-keep-1"));
  api.post.mockRejectedValueOnce({ message: "Network Error" });
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  await screen.findByRole("status");
  fireEvent.change(screen.getByTestId("practice-draft-text-0"), { target: { value: "Practise two-point for a full lap." } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "request_id_reused", message: "Used." } } } });
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByTestId("practice-draft-saved")).toHaveTextContent("1 item added to the rider's practice list. 1 had already been added");
  expect(saves()[0][1].request_id).toBe(saves()[1][1].request_id);
});

test("a refusal after a reused request id still says the later edit was not saved", async () => {
  await open();
  await draftItems();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "request_id_reused", message: "Used." } } } });
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Restricted." } } });
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByRole("status")).toHaveTextContent("1 added. 1 had already been added, so the later edit was not saved. Restricted.");
});

test("a draft the server can't read says so, and doesn't suggest an item may have been added", async () => {
  await open();
  await draftItems();
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: "ai_original_source_unavailable", message: "The original source text is unavailable." } } } });
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  const status = await screen.findByRole("status");
  expect(status).toHaveTextContent("The original source text is unavailable.");
  expect(status).not.toHaveTextContent("may have been added");
});

test("two items with the same text are two items", async () => {
  await open();
  await draftItems();
  fireEvent.change(screen.getByTestId("practice-draft-text-1"), { target: { value: "Practise two-point at the walk." } });
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByTestId("practice-draft-saved")).toHaveTextContent("2 items added");
  expect(saves()[0][1].request_id).not.toBe(saves()[1][1].request_id);
});

test("a refusal shows the server's reason and keeps the unsaved item", async () => {
  await open();
  await draftItems();
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Only this rider's trainer keep their list." } } });
  fireEvent.click(screen.getByTestId("practice-draft-confirm"));
  expect(await screen.findByRole("status")).toHaveTextContent("Only this rider's trainer");
  expect(screen.getByTestId("practice-draft-text-0")).toHaveValue("Practise two-point at the walk.");
});

test("an item with no text can't be confirmed", async () => {
  await open();
  await draftItems();
  fireEvent.change(screen.getByTestId("practice-draft-text-0"), { target: { value: "   " } });
  fireEvent.click(screen.getByTestId("practice-draft-keep-1"));
  expect(screen.getByTestId("practice-draft-confirm")).toBeDisabled();
});

test("discard goes back to the picker and saves nothing", async () => {
  await open();
  await draftItems();
  fireEvent.click(screen.getByTestId("practice-draft-discard"));
  expect(await screen.findByTestId("practice-draft-choices")).toBeInTheDocument();
  expect(saves()).toHaveLength(0);
});

test("a refused lane shows the server's reason", async () => {
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: { message: "Only this rider's trainer keep their practice list." } } } });
  render(<PracticeChecklistDraft lessonId="l1" />);
  fireEvent.click(screen.getByTestId("practice-draft-toggle-l1"));
  expect(await screen.findByRole("status")).toHaveTextContent("Only this rider's trainer");
});
