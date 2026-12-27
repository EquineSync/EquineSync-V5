// FF-28-R001 Unread, section 2 of #1701 comment 7667143793: "Mark all as read" asks the server to keep one time for this
// reader and barn, then reads the list again and says what happened, in words.
import React, { useRef } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));

import { api } from "../lib/api";
import MarkAllRead from "./MarkAllRead";

const REQUEST = { _expectedUser: "owner", _expectedBarn: "barn" };
const MARKED = "Everything in Unread when this list was loaded is now marked as read.";
const AS_OF = "2026-12-13T15:00:00.000000+00:00";

function Page({ show = true, onMarked = () => {} }) {
  const heading = useRef(null);
  return (<div>
    <h2 ref={heading} tabIndex={-1}>Conversations</h2>
    <MarkAllRead request={REQUEST} show={show} asOf={AS_OF} onMarked={onMarked} focusAfter={heading} />
  </div>);
}

beforeEach(() => { jest.clearAllMocks(); });

test("it keeps the mark for this reader and barn, reads the list again, and says so", async () => {
  api.post.mockResolvedValue({ data: { marked_through: "2026-12-13T15:00:00.000000+00:00" } });
  const onMarked = jest.fn();
  render(<Page onMarked={onMarked} />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  expect(await screen.findByText(MARKED)).toHaveAttribute("role", "status");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/messages/unread/mark-all-read", { as_of: AS_OF }, REQUEST);
  expect(onMarked).toHaveBeenCalledTimes(1);
});

test("while it is being kept the button says so, stays focusable, and a second press sends nothing", async () => {
  let land;
  api.post.mockImplementation(() => new Promise((resolve) => { land = resolve; }));
  render(<Page />);
  const button = screen.getByRole("button", { name: "Mark all as read" });
  button.focus();
  fireEvent.click(button);
  const busy = await screen.findByRole("button", { name: "Marking as read…" });
  expect(busy).toHaveAttribute("aria-disabled", "true");
  expect(busy).not.toBeDisabled();
  expect(document.activeElement).toBe(busy);
  fireEvent.click(busy);
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { land({ data: {} }); });
  expect(screen.getByRole("button", { name: "Mark all as read" })).not.toHaveAttribute("aria-disabled");
});

test("a mark that can't be kept says so, and the list isn't read again", async () => {
  api.post.mockRejectedValue({ response: { status: 503 } });
  const onMarked = jest.fn();
  render(<Page onMarked={onMarked} />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Messages couldn't be marked as read. Try again.");
  expect(screen.queryByText(MARKED)).toBeNull();
  expect(onMarked).not.toHaveBeenCalled();
  // Pressing again tries again, and the failure goes.
  api.post.mockResolvedValue({ data: {} });
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  expect(await screen.findByText(MARKED)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("Unread no longer offered (404) says so, never that it failed", async () => {
  api.post.mockRejectedValue({ response: { status: 404 } });
  render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Unread messages aren't available now. Open All Messages from the menu.");
});

test("with nothing to mark there is no button, but what was said stays on the page", async () => {
  api.post.mockResolvedValue({ data: {} });
  const { rerender } = render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  await screen.findByText(MARKED);
  rerender(<Page show={false} />);
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
  expect(screen.getByText(MARKED)).toBeInTheDocument();
});

test("the button taken away while it had focus hands focus to the list's heading", async () => {
  api.post.mockResolvedValue({ data: {} });
  const { rerender } = render(<Page />);
  const button = screen.getByRole("button", { name: "Mark all as read" });
  button.focus();
  fireEvent.click(button);
  await screen.findByText(MARKED);
  rerender(<Page show={false} />);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Conversations" })));
});

test("the button taken away while focus was elsewhere moves nothing", async () => {
  const { rerender } = render(<Page />);
  const other = document.createElement("input");
  document.body.appendChild(other);
  other.focus();
  rerender(<Page show={false} />);
  expect(document.activeElement).toBe(other);
  other.remove();
});

test("a mark that lands after the page has gone changes nothing", async () => {
  let land;
  api.post.mockImplementation(() => new Promise((resolve) => { land = resolve; }));
  const onMarked = jest.fn();
  const { unmount } = render(<Page onMarked={onMarked} />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  unmount();
  await act(async () => { land({ data: {} }); });
  expect(onMarked).not.toHaveBeenCalled();
});

// Review 1: the mark covers only what the list on screen could show, so it names when that list was read.
test("without the time its list was read there is no button", () => {
  render(<MarkAllRead request={REQUEST} show asOf={null} onMarked={() => {}} />);
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
});

test("a 403 or 409 says it can't be done here, never to try again", async () => {
  for (const status of [403, 409]) {
    api.post.mockRejectedValueOnce({ response: { status } });
    const { unmount } = render(<Page />);
    fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Messages can't be marked as read from this account here.");
    unmount();
  }
});

test("the status line is on the page before anything is written into it, so it is announced", () => {
  render(<Page />);
  const line = screen.getByRole("status");
  expect(line).toBeEmptyDOMElement();
  expect(line.className).not.toContain("hidden");
});

// Review 2: once there is nothing to mark, a failure said earlier goes with the button.
test("a failure said earlier goes once there is nothing to mark", async () => {
  api.post.mockRejectedValue({ response: { status: 503 } });
  const { rerender } = render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  await screen.findByRole("alert");
  rerender(<Page show={false} />);
  expect(screen.queryByRole("alert")).toBeNull();
});

// Review 4: a mark that fails after a finished read has left nothing to mark says nothing; there is nothing to retry.
test("a failure that lands once there is nothing to mark says nothing", async () => {
  let fail;
  api.post.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject; }));
  const { rerender } = render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  rerender(<Page show={false} />);
  await act(async () => { fail({ response: { status: 503 } }); });
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a failure that lands while the list is still reading is said", async () => {
  let fail;
  api.post.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject; }));
  const heading = { current: null };
  const { rerender } = render(<MarkAllRead request={REQUEST} show asOf={AS_OF} onMarked={() => {}} focusAfter={heading} />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  rerender(<MarkAllRead request={REQUEST} show={false} asOf={AS_OF} onMarked={() => {}} focusAfter={heading} settled={false} />);
  await act(async () => { fail({ response: { status: 503 } }); });
  expect(screen.getByRole("alert")).toHaveTextContent("Messages couldn't be marked as read. Try again.");
});

// Review 6: an answer refused on its way back (another session took over) may or may not have been kept, so nothing is
// said of it; the page's own notice asks for the session to be confirmed.
test("an answer the session refused on its way back says nothing", async () => {
  api.post.mockRejectedValue(Object.assign(new Error("earlier session"), { refusedOnReturn: true }));
  render(<Page />);
  fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Mark all as read" })).not.toHaveAttribute("aria-disabled"));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText("Everything in Unread when this list was loaded is now marked as read.")).toBeNull();
});
