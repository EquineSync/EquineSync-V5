// FF-28-R012 PR 1 (`messaging_list_states`, live): the staff inbox says whether it is loading, couldn't load, or is
// empty, in words, so a failed load never reads as "no messages"; Retry reads it again; the draft being written
// survives a load error; the composer's fields are labelled; and it all works by keyboard at 320 px.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", full_name: "Viewing Manager" } }) }));
const mockDraft = {};
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "manager", _expectedBarn: "barn" };
  return { __esModule: true, default: (options) => { mockDraft.onLock = options.onLock; mockDraft.onSuccess = options.onSuccess;
    return { requestContext, recovery: { ready: true }, busy: false, pending: Boolean(mockDraft.pending) }; } };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, clearDisplay: () => {} }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);
jest.mock("../components/MessageOutcomes", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const LOADING = "Loading messages…";
const FAILED = "Messages couldn't be loaded. Nothing has been changed. Try again.";
const STALE = "Messages couldn't be refreshed. What's shown may be out of date. Try again.";
const EMPTY = "No messages yet.";
const message = (id, extra = {}) => ({ id, subject: `Subject ${id}`, body: `Body ${id}`, from_user_id: "owner", from_name: "Olive Owner",
  visibility: "staff_only", created_at: "2026-11-01", attachments: [], read_by: [], ...extra });
const reads = () => api.get.mock.calls.filter(([path]) => path === "/messages").length;

// Each answer to GET /messages, in order; the last repeats.
function serve(...answers) {
  let n = 0;
  api.get.mockImplementation((path) => {
    if (path !== "/messages") return Promise.resolve({ data: [] });
    const answer = answers[Math.min(n++, answers.length - 1)];
    if (answer === "pending") return new Promise(() => {});
    if (answer instanceof Error) return Promise.reject(answer);
    return Promise.resolve({ data: answer });
  });
}

async function open() {
  await act(async () => {
    render(<MemoryRouter initialEntries={["/messaging"]}><Routes><Route path="/messaging" element={<Messaging />} /></Routes></MemoryRouter>);
  });
}
const inbox = () => screen.getByTestId("messaging-inbox");

beforeEach(() => { jest.clearAllMocks(); mockDraft.pending = false; api.post.mockResolvedValue({ data: {} }); });

test("while the inbox loads it says so, and says nothing about having no messages", async () => {
  serve("pending");
  await open();
  expect(within(inbox()).getByRole("status")).toHaveTextContent(LOADING);
  expect(inbox()).not.toHaveTextContent(EMPTY);
});

test("a failed load says so in words, never that there are no messages", async () => {
  serve(new Error("down"));
  await open();
  expect(within(inbox()).getByRole("alert")).toHaveTextContent(FAILED);
  expect(inbox()).not.toHaveTextContent(EMPTY);
  expect(inbox()).not.toHaveTextContent(LOADING);
});

test("Retry reads the inbox again and shows what arrives", async () => {
  serve(new Error("down"), [message("m1")]);
  await open();
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  expect(await screen.findByTestId("message-row-m1")).toBeInTheDocument();
  expect(reads()).toBe(2);
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
  expect(within(inbox()).getByRole("status")).toHaveTextContent(/^$/);
});

test("while Retry reads, the inbox says it is loading, not the old failure", async () => {
  serve(new Error("down"), "pending");
  await open();
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  expect(within(inbox()).getByRole("status")).toHaveTextContent(LOADING);
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
});

test("an inbox that loaded with nothing in it says so and points to the form", async () => {
  serve([]);
  await open();
  expect(inbox()).toHaveTextContent(EMPTY);
  await userEvent.click(within(inbox()).getByRole("button", { name: "Write a message" }));
  expect(screen.getByLabelText("Subject")).toHaveFocus();
});

test("a loaded inbox shows its messages and no state line", async () => {
  serve([message("m1"), message("m2")]);
  await open();
  expect(screen.getByTestId("message-row-m1")).toBeInTheDocument();
  expect(screen.getByTestId("message-row-m2")).toBeInTheDocument();
  expect(inbox()).not.toHaveTextContent(EMPTY);
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
  expect(within(inbox()).getByRole("status")).toHaveTextContent(/^$/);
});

test("a refresh that fails keeps the list but says it may be out of date, and Retry clears that", async () => {
  serve([message("m1")], new Error("down"), [message("m1"), message("m2")]);
  await open();
  await screen.findByTestId("message-row-m1");
  // Acknowledging reads the inbox again; this read fails.
  await act(async () => { screen.getByTestId("message-ack-m1").click(); });
  expect(within(inbox()).getByRole("alert")).toHaveTextContent(STALE);
  expect(screen.getByTestId("message-row-m1")).toBeInTheDocument();
  expect(inbox()).not.toHaveTextContent(EMPTY);
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  expect(await screen.findByTestId("message-row-m2")).toBeInTheDocument();
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
});

test("a message being written survives a failed load and a Retry", async () => {
  serve(new Error("down"), new Error("still down"), [message("m1")]);
  await open();
  await userEvent.type(screen.getByLabelText("Subject"), "Farrier Friday");
  await userEvent.type(screen.getByLabelText("Message"), "Bring Comet in");
  await userEvent.selectOptions(screen.getByLabelText("Visibility"), "owner_visible");
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  expect(within(inbox()).getByRole("alert")).toHaveTextContent(FAILED);
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  await screen.findByTestId("message-row-m1");
  expect(screen.getByLabelText("Subject")).toHaveValue("Farrier Friday");
  expect(screen.getByLabelText("Message")).toHaveValue("Bring Comet in");
  expect(screen.getByLabelText("Visibility")).toHaveValue("owner_visible");
});

test("the composer's subject, message and visibility have visible labels", async () => {
  serve([]);
  await open();
  for (const name of ["Subject", "Message", "Visibility"]) {
    const field = screen.getByLabelText(name);
    const label = document.querySelector(`label[for="${field.id}"]`);
    expect(label).not.toBeNull();
    expect(label).toHaveTextContent(name);
    expect(label.className).not.toMatch(/sr-only|platinum|inkSoft/);
  }
});

test("a locked session hides the list without claiming it is empty", async () => {
  serve([message("m1")]);
  await open();
  await screen.findByTestId("message-row-m1");
  // The status region is already on the page, so screen readers announce what is written into it.
  const region = within(inbox()).getByRole("status");
  await act(async () => { mockDraft.onLock(); });
  expect(screen.queryByTestId("message-row-m1")).not.toBeInTheDocument();
  expect(within(inbox()).getByRole("status")).toBe(region);
  expect(region).toHaveTextContent("Messages are hidden while this session is locked.");
  // Nothing may hide the region while it is empty (Tailwind's empty:hidden would take it out of the accessibility tree).
  expect(region.className).not.toMatch(/(^|\s)(empty:)?hidden(\s|$)/);
  expect(inbox()).not.toHaveTextContent(EMPTY);
});

test("an answer that arrives after a lock shows nothing", async () => {
  let arrive;
  api.get.mockImplementation((path) => path === "/messages" ? new Promise((resolve) => { arrive = resolve; }) : Promise.resolve({ data: [] }));
  await open();
  await act(async () => { mockDraft.onLock(); });
  await act(async () => { arrive({ data: [message("m1")] }); });
  expect(screen.queryByTestId("message-row-m1")).not.toBeInTheDocument();
  expect(inbox()).not.toHaveTextContent(EMPTY);
});

// jsdom lays nothing out, so the 320 px width is checked in Chromium (see the PR); this is the keyboard path.
test("the form and Retry are reached and used by keyboard", async () => {
  serve(new Error("down"), [message("m1")]);
  await open();
  const user = userEvent.setup();
  act(() => screen.getByLabelText("Subject").focus());
  await user.keyboard("Hello");
  await user.tab();
  expect(screen.getByLabelText("Message")).toHaveFocus();
  await user.tab();
  expect(screen.getByLabelText("Visibility")).toHaveFocus();
  const retry = within(inbox()).getByRole("button", { name: "Retry" });
  for (let i = 0; i < 20 && document.activeElement !== retry; i += 1) await user.tab();
  expect(retry).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(await screen.findByTestId("message-row-m1")).toBeInTheDocument();
  expect(screen.getByLabelText("Subject")).toHaveValue("Hello");
});

test("long words in a message wrap instead of widening the page", async () => {
  const long = "x".repeat(400);
  serve([message("m1", { subject: long, body: long, from_name: long })]);
  await open();
  const row = screen.getByTestId("message-row-m1");
  expect(row.className).toMatch(/\bmin-w-0\b/);
  expect(row.className).toMatch(/\bbreak-words\b/);
});

function deferredReads(first) {
  const pending = [];
  let served = false;
  api.get.mockImplementation((path) => {
    if (path !== "/messages") return Promise.resolve({ data: [] });
    if (!served) { served = true; return Promise.resolve({ data: first }); }
    return new Promise((resolve, reject) => pending.push({ resolve, reject }));
  });
  return pending;
}

test("an older read that finishes last never overrides a newer one", async () => {
  const pending = deferredReads([message("m1")]);
  await open();
  await screen.findByTestId("message-row-m1");
  await act(async () => { screen.getByTestId("message-ack-m1").click(); });   // read A
  await act(async () => { screen.getByTestId("message-ack-m1").click(); });   // read B
  expect(pending).toHaveLength(2);
  await act(async () => { pending[1].resolve({ data: [message("m1"), message("m2")] }); });
  await act(async () => { pending[0].reject(new Error("timed out")); });
  expect(screen.getByTestId("message-row-m2")).toBeInTheDocument();
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
});

test("a newer read that failed isn't hidden by an older one that succeeds afterwards", async () => {
  const pending = deferredReads([message("m1")]);
  await open();
  await screen.findByTestId("message-row-m1");
  await act(async () => { screen.getByTestId("message-ack-m1").click(); });
  await act(async () => { screen.getByTestId("message-ack-m1").click(); });
  await act(async () => { pending[1].reject(new Error("down")); });
  await act(async () => { pending[0].resolve({ data: [message("m1"), message("old")] }); });
  expect(within(inbox()).getByRole("alert")).toHaveTextContent(STALE);
  expect(screen.queryByTestId("message-row-old")).not.toBeInTheDocument();
});

test("Retry pressed without taking focus (a Safari or iOS click, a voice command) still moves focus to the inbox heading", async () => {
  serve(new Error("down"), "pending");
  await open();
  act(() => { document.activeElement?.blur?.(); });
  await act(async () => { fireEvent.click(within(inbox()).getByRole("button", { name: "Retry" })); });
  expect(within(inbox()).getByRole("heading", { name: "Inbox" })).toHaveFocus();
});

test("Retry keeps keyboard focus in the inbox", async () => {
  serve(new Error("down"), "pending");
  await open();
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  expect(within(inbox()).getByRole("heading", { name: "Inbox" })).toHaveFocus();
});

test("Retry on a list that may be out of date says it is refreshing, keeps the list, and offers no second Retry", async () => {
  serve([message("m1")], new Error("down"), "pending");
  await open();
  await screen.findByTestId("message-row-m1");
  await act(async () => { screen.getByTestId("message-ack-m1").click(); });
  await userEvent.click(within(inbox()).getByRole("button", { name: "Retry" }));
  expect(within(inbox()).getByRole("status")).toHaveTextContent("Refreshing messages…");
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
  expect(within(inbox()).queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  expect(screen.getByTestId("message-row-m1")).toBeInTheDocument();
});

test("an answer that isn't a list is a failed load, not an empty inbox", async () => {
  serve({ not: "a list" });
  await open();
  expect(within(inbox()).getByRole("alert")).toHaveTextContent(FAILED);
  expect(inbox()).not.toHaveTextContent(EMPTY);
});

test("long file names and names in the acknowledgment line wrap too", async () => {
  const long = "Farrier_invoice_" + "x".repeat(300) + ".pdf";
  serve([message("m1", { attachments: [{ id: "a1", filename: long }], read_by: [{ user_id: "u", name: long, at: "x" }] })]);
  await open();
  for (const element of [screen.getByTestId("message-attachment-a1"), screen.getByTestId("message-read-by-m1")]) {
    expect(element.className).toMatch(/\bmin-w-0\b/);
    expect(element.className).toMatch(/\bmax-w-full\b/);
    expect(element.className).toMatch(/\bbreak-words\b/);
  }
});

test("a correction saved after a lock reads nothing, and the list stays hidden", async () => {
  serve([message("m1", { from_user_id: "manager", can_correct: true })], new Error("down"));
  let saved;
  api.post.mockImplementation((path) => path.endsWith("/corrections") ? new Promise((resolve) => { saved = resolve; }) : Promise.resolve({ data: {} }));
  await open();
  await screen.findByTestId("message-row-m1");
  fireEvent.click(screen.getByTestId("message-correct-m1"));
  const form = screen.getByTestId("message-correction-form-m1");
  fireEvent.change(within(form).getByLabelText("Corrected message"), { target: { value: "New wording." } });
  await act(async () => { fireEvent.click(within(form).getByRole("button", { name: "Save correction" })); });
  await act(async () => { mockDraft.onLock(); });
  const before = reads();
  await act(async () => { saved({ data: {} }); });
  expect(reads()).toBe(before);
  expect(screen.queryByTestId("message-row-m1")).not.toBeInTheDocument();
  expect(within(inbox()).getByRole("status")).toHaveTextContent("Messages are hidden while this session is locked.");
  expect(within(inbox()).queryByRole("alert")).not.toBeInTheDocument();
});

test("when another read clears the failure while Retry has focus, focus moves to the inbox heading", async () => {
  serve(new Error("down"), [message("m1")]);
  await open();
  act(() => within(inbox()).getByRole("button", { name: "Retry" }).focus());
  await act(async () => { mockDraft.onSuccess(); });   // a sent message reads the inbox again
  await screen.findByTestId("message-row-m1");
  expect(within(inbox()).getByRole("heading", { name: "Inbox" })).toHaveFocus();
});

test("an empty inbox whose refresh fails still says it had no messages, and that this may be out of date", async () => {
  serve([], new Error("down"));
  await open();
  await act(async () => { mockDraft.onSuccess(); });
  expect(within(inbox()).getByRole("alert")).toHaveTextContent(STALE);
  expect(inbox()).toHaveTextContent(EMPTY);
});

test("Write a message can't be pressed while the form is held", async () => {
  mockDraft.pending = true;
  serve([]);
  await open();
  const button = within(inbox()).getByRole("button", { name: "Write a message" });
  expect(button).toBeDisabled();
  // .btn-secondary has no disabled look of its own, so the button says it with its own classes.
  expect(button.className).toMatch(/\bdisabled:opacity-50\b/);
});
