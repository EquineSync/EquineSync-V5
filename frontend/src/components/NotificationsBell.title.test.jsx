// The bell shows each notice's stored title above its summary (lead, 15 Nov 2026: a trainer's "Lesson cancelled" card
// never said it was cancelled).
import React from "react";
import { screen, render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft",()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import NotificationsBell, { noticeTitle } from "./NotificationsBell";

const at = "2026-11-15T08:00:00Z";
const items = [
  { id: "lesson", read_at: null, event_type: "lesson.cancelled", title: "Lesson cancelled",
    summary: "Sat 15 Nov, 10:00 with Pat", occurred_at: at },
  { id: "untitled", read_at: null, event_type: "document.requested", title: "document.requested",
    summary: "A document was requested", occurred_at: at },
  { id: "task", read_at: null, event_type: "task.completed", title: "Feed", summary: "Feed marked done", occurred_at: at },
  { id: "ward", read_at: null, event_type: "lesson.booked", title: "For Sam: Lesson booked", guardian_copy_for: "sam",
    summary: "Sun 16 Nov, 09:00", occurred_at: at },
];

beforeEach(() => {
  jest.clearAllMocks();
  activeBarn.clear();
  useAuth.mockReturnValue({ user: { id: "t", role: "trainer", barn_id: "barn" } });
  api.get.mockResolvedValue({ data: { unread: 4, items } });
  api.post.mockResolvedValue({ data: { ok: true } });
});

test("the stored title is shown, bold, above the summary", async () => {
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  const title = await screen.findByTestId("notification-title-lesson");
  expect(title).toHaveTextContent("Lesson cancelled");
  expect(title).toHaveClass("font-semibold");
  const card = screen.getByTestId("notification-lesson");
  expect(card.textContent.indexOf("Lesson cancelled")).toBeLessThan(card.textContent.indexOf("Sat 15 Nov, 10:00 with Pat"));
  expect(screen.getByTestId("notification-title-ward")).toHaveTextContent("For Sam: Lesson booked");
});

test("an event-type fallback or a title the summary already says is not repeated", async () => {
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await screen.findByTestId("notification-title-lesson");
  expect(screen.queryByTestId("notification-title-untitled")).not.toBeInTheDocument();
  expect(screen.queryByTestId("notification-title-task")).not.toBeInTheDocument();
  expect(screen.getByTestId("notification-untitled")).not.toHaveTextContent("document.requested");
});

test("a guardian's copy of an untitled or repeated title keeps only who it is for", () => {
  const g = { guardian_copy_for: "sam" };
  expect(noticeTitle({ ...g, title: "For Sam: Feed", event_type: "task.completed", summary: "Feed marked done" })).toBe("For Sam");
  expect(noticeTitle({ ...g, title: "For Sam: Barn X: document.requested", event_type: "document.requested",
    summary: "Barn X: a document was requested" })).toBe("For Sam");
  expect(noticeTitle({ title: "Barn X: document.requested", event_type: "document.requested", summary: "y" })).toBe("");
  expect(noticeTitle({ ...g, title: "For Sam:", event_type: "x.y", summary: "y" })).toBe("For Sam");
  // A title that only starts like a guardian's copy is a title (routes/community_help: "For your information: ...").
  expect(noticeTitle({ title: "For your information: Feed", event_type: "community.help", summary: "Feed marked done" }))
    .toBe("For your information: Feed");
});

test("a summary that only starts with the same letters does not hide the title", () => {
  expect(noticeTitle({ title: "Feed", event_type: "task.issue", summary: "Feeder broken in stall 4" })).toBe("Feed");
});

test("a guardian's copy of an untitled row keeps only who it is for", () => {
  expect(noticeTitle({ guardian_copy_for: "sam", title: "For Sam: task.created", event_type: "task.created", summary: "x" })).toBe("For Sam");
  expect(noticeTitle({ title: "  ", summary: "x" })).toBe("");
  expect(noticeTitle({ summary: "x" })).toBe("");
});

test("a long title wraps and stops at two lines", async () => {
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  expect(await screen.findByTestId("notification-title-lesson")).toHaveClass("break-words", "line-clamp-2");
});

test("a summary that says the title anywhere, as a whole phrase, hides it", () => {
  // routes/broadcasts.py: a broadcast's summary is "<sender>: <subject>", a reply's is 'A reply to "<subject>"'.
  expect(noticeTitle({ title: "Hay delivery Monday", event_type: "broadcast.sent", summary: "Pat Lee: Hay delivery Monday" })).toBe("");
  expect(noticeTitle({ title: "Hay delivery Monday", event_type: "broadcast.reply",
    summary: 'A reply to "Hay delivery Monday"' })).toBe("");
  expect(noticeTitle({ guardian_copy_for: "sam", title: "For Sam: Hay delivery Monday", event_type: "broadcast.sent",
    summary: "Pat Lee: Hay delivery Monday" })).toBe("For Sam");
  // Inside a longer word it is not the title said again.
  expect(noticeTitle({ title: "Hay", event_type: "broadcast.sent", summary: "Pat Lee: Haylage arrives Monday" })).toBe("Hay");
  expect(noticeTitle({ title: "Feed", event_type: "task.issue", summary: "Bute and Feeder notes" })).toBe("Feed");
});
