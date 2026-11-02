// Only barn management posts a message with no person addressed; anyone else
// is told to choose a horse and its people before anything is sent.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today" }));
const mockUser = { current: { id: "me", role: "trainer" } };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser.current }) }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: () => {} }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
import { api } from "../lib/api";
import Messaging from "./Messaging";

async function fillAndSend() {
  await userEvent.type(screen.getByPlaceholderText("Subject"), "Arena closed");
  await userEvent.type(screen.getByPlaceholderText("Message…"), "Footing work all day");
  await userEvent.click(screen.getByTestId("message-send"));
}

beforeEach(() => { api.get.mockResolvedValue({ data: [] }); api.post.mockReset(); api.post.mockResolvedValue({ data: { id: "m1" } }); });

test.each(["trainer", "groom", "working_student"])("a %s with no horse chosen is told why and nothing is sent", async (role) => {
  mockUser.current = { id: "me", role };
  render(<Messaging />);
  await fillAndSend();
  expect(await screen.findByText(/Only barn management can post a message that is not addressed to a person/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["barn_manager", "barn_owner", "admin"])("%s can still post a notice to the whole barn", async (role) => {
  mockUser.current = { id: "me", role };
  render(<Messaging />);
  await fillAndSend();
  expect(api.post).toHaveBeenCalledWith("/messages", expect.objectContaining({ subject: "Arena closed" }), expect.anything());
  expect(screen.queryByText(/Only barn management can post/)).toBeNull();
});
