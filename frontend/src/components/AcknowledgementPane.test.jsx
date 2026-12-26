// FF-30-R002 PR B, review 6: the pane settles even when the reload it asks for fails, never going back to offering a
// choice the server has already refused.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import AcknowledgementPane from "./AcknowledgementPane";

const SHA = "a".repeat(64);
const doc = { id: "r1", display_name: "Arena rules", acknowledgement: { state: "offered", version: 1 } };
const offered = { request_id: "r1", version_id: "v1", version: 1, sha256: SHA, text: "Arena rules\n", receipt: null };

test("answered elsewhere, its own record unreadable and the reload failing: it says it was already answered", async () => {
  api.get.mockResolvedValueOnce({ data: offered }).mockRejectedValue(new Error("Network Error"));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  const onDecided = jest.fn(() => Promise.reject(new Error("the list couldn't be read")));
  render(<AcknowledgementPane doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(onDecided).toHaveBeenCalledTimes(1);
  expect(screen.getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toHaveFocus();
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
});

test("an answer recorded here stays said when the reload after it fails", async () => {
  api.get.mockResolvedValueOnce({ data: offered });
  api.post.mockResolvedValue({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } });
  const onDecided = jest.fn(() => Promise.reject(new Error("the list couldn't be read")));
  render(<AcknowledgementPane doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(screen.getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
  expect(screen.queryByText("That didn't go through. Try again.")).toBeNull();
});

test("focus moves once per answer: a later change to the card never takes it, even from the page itself", async () => {
  api.get.mockResolvedValueOnce({ data: offered }).mockRejectedValue(new Error("Network Error"));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  const { rerender } = render(<AcknowledgementPane doc={doc} onDecided={() => Promise.resolve()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(screen.getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toHaveFocus();
  document.activeElement.blur();
  rerender(<AcknowledgementPane doc={{ ...doc, acknowledgement: { state: "accepted", version: 1 } }} onDecided={() => Promise.resolve()} />);
  expect(screen.getByText("You accepted version 1 in the app. This isn't a legal signature.")).not.toHaveFocus();
  expect(document.body).toHaveFocus();
});

// The lead's review of #1962: a refusal the facility gate says in plain words (a read-only barn: core/tenancy
// READ_ONLY_DETAIL) reaches the person as it is, never "Try again", which can't work; a 404 is not available now.
const READ_ONLY = "This barn is read-only until the subscription payment is made. Viewing and exporting records still work.";

test.each([
  [403, READ_ONLY, READ_ONLY],
  [404, "Not Found", "This acknowledgement isn't available in the app now."],
])("an answer refused %s is said in words that fit it, never to try again", async (status, detail, words) => {
  api.get.mockResolvedValueOnce({ data: offered });
  api.post.mockRejectedValue({ response: { status, data: { detail } } });
  render(<AcknowledgementPane doc={doc} onDecided={() => Promise.resolve()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(screen.getByRole("alert")).toHaveTextContent(words);
  expect(screen.queryByText(/Try again/)).toBeNull();
});

test("reading it while it isn't available says so, never to try again", async () => {
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Not Found" } } });
  render(<AcknowledgementPane doc={doc} onDecided={() => Promise.resolve()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("This acknowledgement isn't available in the app now.");
});

// Review 9 of the follow-up: only a refusal (403) is said in the server's plain words; a sign-in answer's words
// ("Not authenticated", "Invalid token") are for the app, not the person.
test.each(["Not authenticated", "Invalid token"])("a sign-in answer (%s) is never shown as it comes", async (detail) => {
  api.get.mockResolvedValueOnce({ data: offered });
  api.post.mockRejectedValue({ response: { status: 401, data: { detail } } });
  render(<AcknowledgementPane doc={doc} onDecided={() => Promise.resolve()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("That didn't go through. Try again.");
  expect(screen.queryByText(detail)).toBeNull();
});
