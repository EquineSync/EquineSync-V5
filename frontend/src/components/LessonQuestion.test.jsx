// FF-14-R010 (b): Ask Trainer about one use on My Lessons. The server says whether the reader may ask (can_ask) and
// reads their latest question's state (question); the screen says both in words and keeps a refused draft.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import LessonQuestion, { EMPTY, QUESTION_STATE, REFUSED } from "./LessonQuestion";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const CONFIG = { _expectedUser: "rider-1", _expectedBarn: "barn-1" };
const use = (extra = {}) => ({ kind: "lesson", credits: 1, returned: false, returned_to: null,
  lesson: { id: "l1", start_time: "2026-03-02T16:00:00+00:00", trainer_name: "Morgan Reyes" }, ...extra });
const show = (row) => render(<LessonQuestion allowanceId="package:p1" use={row} requestConfig={CONFIG} />);
const write = (words) => fireEvent.change(screen.getByLabelText("Your question"), { target: { value: words } });
const send = () => fireEvent.click(screen.getByRole("button", { name: "Send Question" }));

beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: { state: "pending" } }); });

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

const ids = () => api.post.mock.calls.map(([, body]) => body.request_id);
const answers = (status, detail) => ({ response: { status, data: { detail } } });

test("a refusal is the server's sentence and keeps the draft, and the same words tried again are a new request", async () => {
  api.post.mockRejectedValueOnce(answers(403, REFUSED)).mockResolvedValueOnce({ data: { id: "m1" } });
  show(use({ can_ask: true, question: "answered" }));
  expect(screen.getByText("Answered")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("One more question?");
  send();
  expect(await screen.findByRole("alert")).toHaveTextContent(REFUSED);
  expect(screen.getByLabelText("Your question")).toHaveValue("One more question?");
  send();  // the refused request is spent: the server would answer its id "already attempted" for good
  expect(await screen.findByRole("status")).toHaveTextContent("Question open");
  expect(new Set(ids()).size).toBe(2);
});

test.each([
  ["no answer came back", new Error("Network Error")],
  ["the server failed", answers(500, "Internal Server Error")],
  ["the send could not be confirmed", answers(503, { code: "message_send_unknown", message: "Unknown." })],
  ["an earlier try is still being settled", answers(409, { code: "command_pending", message: "Already attempted." })],
])("when %s, it is not called a refusal, and the same words are sent again as the same request", async (_why, error) => {
  api.post.mockRejectedValueOnce(error).mockResolvedValueOnce({ data: { id: "m1" } });
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("Hello?");
  send();
  expect(await screen.findByRole("alert")).toHaveTextContent(/^We could not confirm that\. Try again; it will not be sent twice\.$/);
  expect(screen.getByLabelText("Your question")).toHaveValue("Hello?");
  send();
  expect(await screen.findByRole("status")).toHaveTextContent("Question open");
  expect(ids()).toHaveLength(2);
  expect(new Set(ids()).size).toBe(1);
});

const PENDING = answers(409, { code: "command_pending", message: "Already attempted." });
const sendTwice = async (words) => {   // the first try's answer is lost, then the same words are sent again
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write(words);
  send();
  expect(await screen.findByRole("alert")).toHaveTextContent(/^We could not confirm that\./);
  send();
};

test("a try the server refused, whose answer was lost, goes once more as a new request, and that answer is shown", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(PENDING).mockRejectedValueOnce(answers(403, REFUSED))
    .mockResolvedValueOnce({ data: { id: "m1" } });
  api.get.mockResolvedValue({ data: { state: "rejected", message: "The send was declined." } });
  await sendTwice("Hello?");
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(REFUSED));
  const [first, second, third] = ids();
  expect([first === second, second === third, ids().length]).toEqual([true, false, 3]);
  expect(api.get).toHaveBeenCalledWith(`/messages/send-receipts/${first}`, CONFIG);
  send();
  expect(await screen.findByRole("status")).toHaveTextContent("Question open");
  expect(new Set(ids()).size).toBe(3);  // the refused request is spent too
});

test("a try stored meanwhile reads as sent, and is not sent again", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(PENDING);
  api.get.mockResolvedValue({ data: { state: "completed", result: { id: "m1" } } });
  await sendTwice("Hello?");
  expect(await screen.findByRole("status")).toHaveTextContent("Question open");
  expect(ids()).toHaveLength(2);
});

test("a receipt that can't be read leaves the send unconfirmed, under the same request", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValue(PENDING);
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Receipt not found" } } });
  await sendTwice("Hello?");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByRole("button", { name: "Send Question" })).toBeEnabled());
  expect(screen.getByRole("alert")).toHaveTextContent(/^We could not confirm that\./);
  expect(new Set(ids()).size).toBe(1);
});

test("a send known to have stored nothing says so and is tried again as a new request", async () => {
  const words = "This message wasn't sent: it couldn't be stored just now. Check the message, then send it again.";
  api.post.mockRejectedValueOnce(answers(503, { code: "message_not_sent", message: words })).mockResolvedValueOnce({ data: { id: "m1" } });
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("Hello?");
  send();
  expect(await screen.findByRole("alert")).toHaveTextContent(words);
  send();
  expect(await screen.findByRole("status")).toHaveTextContent("Question open");
  expect(new Set(ids()).size).toBe(2);
});

test("edited words are a new request", async () => {
  api.post.mockRejectedValue(new Error("Network Error"));
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("Hello?");
  send();
  await screen.findByRole("alert");
  write("Hello there?");
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(new Set(ids()).size).toBe(2);
});

test("Ask Trainer moves to the question's field", () => {
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  expect(screen.getByLabelText("Your question")).toHaveFocus();
});

test("an empty question is not sent", () => {
  show(use({ can_ask: true }));
  fireEvent.click(screen.getByRole("button", { name: "Ask Trainer" }));
  write("   ");
  send();
  expect(screen.getByRole("alert")).toHaveTextContent(EMPTY);
  expect(api.post).not.toHaveBeenCalled();
});
