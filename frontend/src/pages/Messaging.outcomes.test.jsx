// FF-28-R009: Recipients shows on the sender's own messages, and on every
// message for the barn's management; never on someone else's message for
// other staff.
import React from "react";
import { act, render, screen } from "@testing-library/react";

let mockUser;
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { ctx: 1 };
  return { __esModule: true, default: () => ({ requestContext, recovery: { ready: true }, busy: false, pending: false }) };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const message = (id, from_user_id) => ({ id, subject: `S ${id}`, body: `B ${id}`, from_user_id, from_name: "Someone",
  visibility: "direct", created_at: "2026-11-02", attachments: [], read_by: [] });

beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: [message("mine", "me"), message("theirs", "other")] }); });

test.each([
  ["groom", ["mine"]],
  ["trainer", ["mine"]],
  ["barn_manager", ["mine", "theirs"]],
  ["barn_owner", ["mine", "theirs"]],
  ["admin", ["mine", "theirs"]],
])("a %s sees Recipients on %j", async (role, shown) => {
  mockUser = { id: "me", role, full_name: "Me" };
  await act(async () => { render(<Messaging />); });
  await screen.findByTestId("message-row-mine");
  for (const id of ["mine", "theirs"]) {
    const outcomes = screen.queryByTestId(`message-outcomes-${id}`);
    if (shown.includes(id)) expect(outcomes).toBeInTheDocument();
    else expect(outcomes).not.toBeInTheDocument();
  }
});
