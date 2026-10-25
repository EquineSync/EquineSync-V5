import React from "react";
import { act, render, screen } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", full_name: "Viewing Manager" } }) }));
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "manager", _expectedBarn: "barn" };
  return { __esModule: true, default: () => ({ requestContext, recovery: { ready: true }, busy: false, pending: false }) };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

beforeEach(() => jest.clearAllMocks());

function message(extra = {}) {
  return { id: "committed-reply", subject: "Ordinary reply", body: "Existing stored reply",
    from_user_id: "owner", visibility: "direct", created_at: "2026-10-19",
    attachments: [], read_by: [], ...extra };
}

test("staff inbox renders the server-provided sender snapshot without a profile lookup", async () => {
  api.get.mockResolvedValue({ data: [message({ from_name: "  Current Owner  " })] });
  await act(async () => {
    render(<Messaging />);
  });
  expect(await screen.findByText("From Current Owner · today")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith("/messages", expect.objectContaining({ _expectedUser: "manager" }));
  expect(api.post).not.toHaveBeenCalled();
});

test.each([undefined, null, "", " \t ", 0, {}, []])("a missing or invalid legacy sender label is neutral, never the viewer (%p)", async from_name => {
  api.get.mockResolvedValue({ data: [message({ from_name })] });
  await act(async () => {
    render(<Messaging />);
  });
  expect(await screen.findByText("From Member · today")).toBeInTheDocument();
  expect(screen.queryByText(/From Viewing Manager/)).not.toBeInTheDocument();
  expect(screen.getByText("Existing stored reply")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
});
