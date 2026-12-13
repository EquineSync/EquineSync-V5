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
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I accept this acknowledgement" })); });
  expect(onDecided).toHaveBeenCalledTimes(1);
  expect(screen.getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toHaveFocus();
  expect(screen.queryByRole("button", { name: "I accept this acknowledgement" })).toBeNull();
});

test("an answer recorded here stays said when the reload after it fails", async () => {
  api.get.mockResolvedValueOnce({ data: offered });
  api.post.mockResolvedValue({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } });
  const onDecided = jest.fn(() => Promise.reject(new Error("the list couldn't be read")));
  render(<AcknowledgementPane doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I accept this acknowledgement" })); });
  expect(screen.getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
  expect(screen.queryByText("That didn't go through. Try again.")).toBeNull();
});

test("focus moves once per answer: a later change to the card never takes it, even from the page itself", async () => {
  api.get.mockResolvedValueOnce({ data: offered }).mockRejectedValue(new Error("Network Error"));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  const { rerender } = render(<AcknowledgementPane doc={doc} onDecided={() => Promise.resolve()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the acknowledgement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I accept this acknowledgement" })); });
  expect(screen.getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toHaveFocus();
  document.activeElement.blur();
  rerender(<AcknowledgementPane doc={{ ...doc, acknowledgement: { state: "accepted", version: 1 } }} onDecided={() => Promise.resolve()} />);
  expect(screen.getByText("You accepted version 1 in the app. This isn't a legal signature.")).not.toHaveFocus();
  expect(document.body).toHaveFocus();
});
