// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// This card's read is GET /messages/unread-summary. A 403 and a 500 are in MessagesForYouCard.test.jsx ("a refused read
// hides the card", "a failed read says Unavailable with the time it was tried, never 0, and can be tried again").
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../../lib/api";
import MessagesForYouCard from "./MessagesForYouCard";

const settle = async () => { await act(async () => {}); };
const show = () => render(<MemoryRouter><MessagesForYouCard /></MemoryRouter>);
const card = () => screen.getByTestId("messages-for-you-card");
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
beforeEach(() => { jest.clearAllMocks(); });

test("a 401 clears what the card showed (its count line, its 'Checked' time, its button) and says to sign in again", async () => {
  const retry = held();
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockReturnValueOnce(retry.promise);
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  // Just before the 401: the failed read's line, the time it was tried and its button are all on the card.
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
  expect(screen.getByTestId("messages-for-you-as-of")).toHaveTextContent(/Checked/);
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeInTheDocument();
  expect(screen.queryByTestId("messages-for-you-read-signed-out")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { retry.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("messages-for-you-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.queryByTestId("messages-for-you-count")).toBeNull();
  expect(card()).not.toHaveTextContent("Unavailable");
  expect(card()).not.toHaveTextContent("not yet acknowledged");
  expect(screen.queryByTestId("messages-for-you-as-of")).toBeNull();
  expect(within(card()).queryByRole("button")).toBeNull();
  expect(within(card()).queryByRole("alert")).toBeNull();
  // The card's own heading and link stay, and no further read is started.
  expect(within(card()).getByRole("link", { name: /Open Messages/ })).toHaveAttribute("href", "/messaging");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("a first read that answers 401 says to sign in again in place of 'Checking your messages…', with no count", async () => {
  const first = held();
  api.get.mockReturnValueOnce(first.promise);
  show();
  await settle();
  expect(card()).toHaveTextContent("Checking your messages…");

  await act(async () => { first.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("messages-for-you-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(card()).not.toHaveTextContent("Checking your messages…");
  expect(screen.queryByTestId("messages-for-you-count")).toBeNull();
  expect(screen.queryByTestId("messages-for-you-as-of")).toBeNull();
  expect(within(card()).queryByRole("button")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(1);
});

// Unchanged.
test("a 404 still hides the card, as a 403 does", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  show();
  await settle();
  expect(screen.queryByTestId("messages-for-you-card")).toBeNull();
  expect(screen.queryByTestId("messages-for-you-read-signed-out")).toBeNull();
});

test("no response is still 'Unavailable' with the time it was tried and Try again, never the sign-in line", async () => {
  api.get.mockRejectedValue(new Error("Network Error"));
  show();
  await settle();
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
  expect(screen.getByTestId("messages-for-you-as-of")).toHaveTextContent(/Checked/);
  expect(within(card()).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByTestId("messages-for-you-read-signed-out")).toBeNull();
});
