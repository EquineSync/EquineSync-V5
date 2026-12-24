// FF-14-R010 (b): a family's question about one lesson is answered from the Lessons page. In staff Messages the question
// says so, for the trainer it was sent to only; a trainer can't reply inside a family's conversation.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Messaging from "./Messaging";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer-1", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: () => {} }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "account", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
jest.mock("../components/MessageOutcomes", () => () => null);

const POINTER = "Answer this question under Lesson Questions on your Lessons page.";
const row = (id, extra = {}) => ({ id, barn_id: "barn", subject: "Question about the lesson on Mon 02 Mar, 10:00",
  body: "Was this the 45-minute lesson?", from_name: "Alex Rider", from_user_id: "rider-1", to_user_id: "trainer-1",
  to_role: null, created_at: "2026-03-03T10:00:00+00:00", read: false, read_by: [], attachments: [], visibility: "owner_visible",
  lesson_question: { lesson_id: "l1", allowance_id: "package:p1", use_kind: "lesson", relation: "rider" }, ...extra });

let inbox;
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages" ? inbox : path === "/messages/recipient-contexts" ? { horses: [] } : [] }));
});

test("the question sent to this trainer points to Lesson Questions; one sent to another trainer, or a plain message, doesn't", async () => {
  inbox = [row("q1"), row("q2", { to_user_id: "trainer-2" }), row("plain", { lesson_question: undefined })];
  render(<MemoryRouter><Messaging /></MemoryRouter>);
  expect(await screen.findByTestId("message-lesson-question-q1")).toHaveTextContent(POINTER);
  expect(screen.getByRole("link", { name: "Lessons" })).toHaveAttribute("href", "/lessons");
  expect(screen.queryByTestId("message-lesson-question-q2")).toBeNull();
  expect(screen.queryByTestId("message-lesson-question-plain")).toBeNull();
});

test("outside a router the pointer is words with no link", async () => {
  inbox = [row("q1")];
  render(<Messaging />);
  expect(await screen.findByTestId("message-lesson-question-q1")).toHaveTextContent(POINTER);
  expect(screen.queryByRole("link", { name: "Lessons" })).toBeNull();
});
