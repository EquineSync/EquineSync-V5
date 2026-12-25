// FF-14-R010 (b): the trainer's Lesson Questions list on the Lessons page, each question with an Answer box.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import LessonQuestions, { ANSWER_REFUSED, EMPTY_ANSWER, UNREAD } from "./LessonQuestions";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "3 Mar", activeBarn: { get: () => "barn-1" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer-1", role: "trainer", barn_id: "barn-1" } }) }));

const QUESTION = { id: "q1", lesson_id: "l1", subject: "Question about the lesson on Mon 02 Mar, 10:00",
  body: "Was this the 45-minute lesson?", asked_at: "2026-03-03T10:00:00+00:00", asked_by: "Alex Rider",
  rider_name: "Alex Rider", relation: "rider" };
const listed = (questions) => api.get.mockResolvedValue({ data: { questions } });

beforeEach(() => jest.clearAllMocks());

test("off (the list answers 404), nothing shows", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  render(<LessonQuestions />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer/lesson-questions", expect.anything()));
  await act(async () => {});
  expect(screen.queryByTestId("lesson-questions")).toBeNull();
});

test.each([["no answer", new Error("Network Error")], ["a server error", { response: { status: 500 } }]])(
  "a list that can't be read (%s) says so, never looks like no questions, and is read again in place", async (_why, error) => {
    api.get.mockRejectedValue(error);
    render(<LessonQuestions />);
    expect(await screen.findByRole("alert")).toHaveTextContent(UNREAD);
    expect(screen.getByRole("heading", { name: "Lesson Questions" })).toBeVisible();
    listed([QUESTION]);
    fireEvent.click(screen.getByRole("button", { name: "Try Again" }));
    expect(await screen.findByTestId("lesson-question-row-q1")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

test("with no open questions, nothing shows", async () => {
  listed([]);
  render(<LessonQuestions />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("lesson-questions")).toBeNull();
});

test("each open question names its lesson, rider and asker, and its answer is sent to it", async () => {
  listed([QUESTION]);
  api.post.mockResolvedValue({ data: { id: "a1" } });
  render(<LessonQuestions />);
  const row = await screen.findByTestId("lesson-question-row-q1");
  expect(row).toHaveTextContent("Question about the lesson on Mon 02 Mar, 10:00");
  expect(row).toHaveTextContent("Rider: Alex Rider · From Alex Rider · 3 Mar");
  expect(row).toHaveTextContent("Was this the 45-minute lesson?");
  fireEvent.change(screen.getByLabelText("Your answer"), { target: { value: "Yes, the full 45 minutes." } });
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Answer sent.");
  const [path, body] = api.post.mock.calls[0];
  expect([path, body.body]).toEqual(["/trainer/lesson-questions/q1/answer", "Yes, the full 45 minutes."]);
  expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(screen.queryByTestId("lesson-question-row-q1")).toBeNull();
});

test("a question from the person who pays for the agreement says so, and nobody else's does", async () => {
  listed([QUESTION, { ...QUESTION, id: "q2", asked_by: "Sam Payer", relation: "payer" }, { ...QUESTION, id: "q3", asked_by: "Jo Guardian", relation: "guardian" }]);
  render(<LessonQuestions />);
  expect(await screen.findByTestId("lesson-question-row-q2")).toHaveTextContent("Rider: Alex Rider · From Sam Payer, who pays for this agreement · 3 Mar");
  expect(screen.getByTestId("lesson-question-row-q1")).toHaveTextContent("From Alex Rider · 3 Mar");
  expect(screen.getByTestId("lesson-question-row-q3")).toHaveTextContent("From Jo Guardian · 3 Mar");
});

test("a refused answer is the server's sentence and keeps the draft", async () => {
  listed([QUESTION]);
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: ANSWER_REFUSED } } });
  render(<LessonQuestions />);
  fireEvent.change(await screen.findByLabelText("Your answer"), { target: { value: "Yes." } });
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(ANSWER_REFUSED);
  expect(screen.getByLabelText("Your answer")).toHaveValue("Yes.");
  expect(screen.getByTestId("lesson-question-row-q1")).toBeVisible();
  api.post.mockResolvedValue({ data: { id: "a1" } });
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Answer sent.");
  expect(new Set(api.post.mock.calls.map(([, body]) => body.request_id)).size).toBe(2);  // the refused request is spent
});

test("an answer whose send got no answer isn't called refused, and is sent again as the same request", async () => {
  listed([QUESTION]);
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: { id: "a1" } });
  render(<LessonQuestions />);
  fireEvent.change(await screen.findByLabelText("Your answer"), { target: { value: "Yes." } });
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/^We could not confirm that\. Try again; it will not be sent twice\.$/);
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Answer sent.");
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(new Set(api.post.mock.calls.map(([, body]) => body.request_id)).size).toBe(1);
});

test("an answer the server refused, whose reply was lost, goes once more as a new request, and that answer is shown", async () => {
  listed([QUESTION]);
  const pending = { response: { status: 409, data: { detail: { code: "command_pending", message: "Already attempted." } } } };
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(pending)
    .mockRejectedValueOnce({ response: { status: 403, data: { detail: ANSWER_REFUSED } } });
  render(<LessonQuestions />);
  fireEvent.change(await screen.findByLabelText("Your answer"), { target: { value: "Yes." } });
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/^We could not confirm that\./);
  api.get.mockResolvedValue({ data: { state: "rejected", message: "The send was declined." } });
  fireEvent.click(screen.getByRole("button", { name: "Send Answer" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(ANSWER_REFUSED));
  expect(screen.getByLabelText("Your answer")).toHaveValue("Yes.");
  const sent = api.post.mock.calls.map(([, body]) => body.request_id);
  expect([sent[0] === sent[1], sent[1] === sent[2], sent.length]).toEqual([true, false, 3]);
});

test("an empty answer is not sent", async () => {
  listed([QUESTION]);
  render(<LessonQuestions />);
  fireEvent.click(await screen.findByRole("button", { name: "Send Answer" }));
  expect(screen.getByRole("alert")).toHaveTextContent(EMPTY_ANSWER);
  expect(api.post).not.toHaveBeenCalled();
});
