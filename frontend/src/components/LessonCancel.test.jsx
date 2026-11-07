import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonCancel from "./LessonCancel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));

const HOUR = 60 * 60 * 1000;
const inHours = (hours) => new Date(Date.now() + hours * HOUR).toISOString();
const lesson = (hours, extra = {}) => ({ id: "lesson-1", status: "scheduled", start_time: inHours(hours), ...extra });
const config = { _expectedUser: "u1" };
const show = (row, onCancelled = jest.fn()) => {
  render(<LessonCancel lesson={row} requestConfig={config} onCancelled={onCancelled} />);
  return onCancelled;
};
const open = () => userEvent.click(screen.getByRole("button", { name: "Cancel lesson" }));
const confirm = () => userEvent.click(screen.getByRole("button", { name: "Cancel this lesson" }));

beforeEach(() => { api.post.mockReset(); });

test("nothing is sent until the person has seen the rule and confirmed", async () => {
  show(lesson(72));
  await open();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByText("Cancelling less than 24 hours before a lesson counts as a late cancel, and the trainer is told.")).toBeInTheDocument();
  expect(screen.getByText("This cancels this lesson only.")).toBeInTheDocument();
  expect(screen.queryByTestId("lesson-cancel-late")).not.toBeInTheDocument();
});

test("the words never mention a credit, a charge or a fee", async () => {
  show(lesson(2));
  await open();
  expect(document.body.textContent).not.toMatch(/credit|charge|fee|refund/i);
});

test("inside 24 hours it says so before they confirm", async () => {
  show(lesson(23));
  await open();
  expect(screen.getByTestId("lesson-cancel-late")).toHaveTextContent("so cancelling it now is a late cancel");
});

test("keeping the lesson sends nothing", async () => {
  show(lesson(72));
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Keep this lesson" }));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Cancel lesson" })).toBeInTheDocument();
});

test("confirming cancels and tells the page", async () => {
  api.post.mockResolvedValue({ data: {} });
  const onCancelled = show(lesson(72));
  await open();
  await confirm();
  await waitFor(() => expect(onCancelled).toHaveBeenCalledTimes(1));
  const [url, body, sent] = api.post.mock.calls[0];
  expect(url).toBe("/my-lessons/lesson-1/cancel");
  expect(body.request_id).toMatch(/^[A-Za-z0-9_.:-]{8,128}$/);
  expect(sent).toBe(config);
});

test("the server's refusal is shown, and a new try is a new request", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "lesson_started", message: "This lesson has already started, so ask your trainer about it." } } } });
  api.post.mockResolvedValueOnce({ data: {} });
  show(lesson(72));
  await open();
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("already started");
  await confirm();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test("a plain refusal is shown as it came", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "A guardian acts for a minor" } } });
  show(lesson(72));
  await open();
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("A guardian acts for a minor");
});

test("no answer keeps the request id, so a retry can't cancel twice", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  api.post.mockResolvedValueOnce({ data: {} });
  show(lesson(72));
  await open();
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("may not have gone through");
  await confirm();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("a server error keeps the request id, because it may have landed", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 502, data: {} } });
  api.post.mockResolvedValueOnce({ data: {} });
  show(lesson(72));
  await open();
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("may not have gone through");
  await confirm();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("keeping the lesson after an unanswered attempt refreshes the page", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  const onCancelled = show(lesson(72));
  await open();
  await confirm();
  await screen.findByRole("alert");
  await userEvent.click(screen.getByRole("button", { name: "Keep this lesson" }));
  expect(onCancelled).toHaveBeenCalledTimes(1);
});

test("keeping the lesson after a refusal just closes", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { message: "No" } } } });
  const onCancelled = show(lesson(72));
  await open();
  await confirm();
  await screen.findByRole("alert");
  await userEvent.click(screen.getByRole("button", { name: "Keep this lesson" }));
  expect(onCancelled).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Cancel lesson" })).toBeInTheDocument();
});

test.each([
  ["a lesson that has started", lesson(-1)],
  ["a cancelled lesson", lesson(72, { status: "cancelled" })],
  ["a completed lesson", lesson(72, { status: "completed" })],
  ["a lesson with only a date", lesson(72, { start_time: "2099-03-10" })],
  ["a start that can't be read", lesson(72, { start_time: "not a time at all" })],
])("%s offers nothing", (_name, row) => {
  show(row);
  expect(screen.queryByRole("button", { name: "Cancel lesson" })).not.toBeInTheDocument();
});
