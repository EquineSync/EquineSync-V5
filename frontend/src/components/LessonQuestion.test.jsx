// FF-14-R010 (b): Ask Trainer about one use on My Lessons. The server says whether the reader may ask (can_ask) and
// reads their latest question's state (question); the screen says both in words and keeps a refused draft.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import LessonQuestion, { EMPTY, QUESTION_STATE, REFUSED } from "./LessonQuestion";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));

const CONFIG = { _expectedUser: "rider-1", _expectedBarn: "barn-1" };
const use = (extra = {}) => ({ kind: "lesson", credits: 1, returned: false, returned_to: null,
  lesson: { id: "l1", start_time: "2026-03-02T16:00:00+00:00", trainer_name: "Morgan Reyes" }, ...extra });
const show = (row) => render(<LessonQuestion allowanceId="package:p1" use={row} requestConfig={CONFIG} />);
const write = (words) => fireEvent.change(screen.getByLabelText("Your question"), { target: { value: words } });
const send = () => fireEvent.click(screen.getByRole("button", { name: "Send Question" }));

beforeEach(() => jest.clearAllMocks());

test("nothing shows for a use the reader may not ask about and never asked about", () => {
  const { container } = show(use());
  expect(container).toBeEmptyDOMElement();
});

test.each(Object.entries(QUESTION_STATE))("a question that is %s says so in words, with no Ask Trainer", (state, words) => {
  show(use({ question: state }));
  expect(screen.getByText(words)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Ask Trainer" })).toBeNull();
});

test("Ask Trainer sends a question about this use and then reads Question open", async () => {
  api.post.mockResolvedValue({ data: { id: "m1" } });
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  expect(screen.getByText("It goes to the trainer who teaches this lesson.")).toBeVisible();
  write("Was this the 45-minute lesson?");
  send();
  expect(await screen.findByRole("status")).toHaveTextContent("Question open");
  expect(api.post).toHaveBeenCalledTimes(1);
  const [path, body, config] = api.post.mock.calls[0];
  expect([path, body.allowance_id, body.lesson_id, body.body, config]).toEqual(
    ["/my-lessons/questions", "package:p1", "l1", "Was this the 45-minute lesson?", CONFIG]);
  expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(screen.queryByRole("button", { name: "Ask Trainer" })).toBeNull();
});

test("a refusal is the server's sentence and keeps the draft; the same draft is retried with the same request id", async () => {
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: REFUSED } } });
  show(use({ can_ask: true, question: "answered" }));
  expect(screen.getByText("Answered")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("One more question?");
  send();
  expect(await screen.findByRole("alert")).toHaveTextContent(REFUSED);
  expect(screen.getByLabelText("Your question")).toHaveValue("One more question?");
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
  write("One more question, please?");
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("a refusal with no sentence reads the refusal words", async () => {
  api.post.mockRejectedValue(new Error("Network Error"));
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("Hello?");
  send();
  expect(await screen.findByRole("alert")).toHaveTextContent(REFUSED);
});

test("an empty question is not sent", () => {
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("   ");
  send();
  expect(screen.getByRole("alert")).toHaveTextContent(EMPTY);
  expect(api.post).not.toHaveBeenCalled();
});
