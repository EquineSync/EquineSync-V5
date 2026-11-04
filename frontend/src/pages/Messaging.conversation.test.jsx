// FF-28-R001: a bell notice's /messaging?conversation=<id> opens that
// conversation on the staff Messaging page, above the inbox.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", full_name: "Viewing Manager" } }) }));
const mockDraft = {};
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "manager", _expectedBarn: "barn" };
  return { __esModule: true, default: (options) => { mockDraft.onLock = options.onLock; return { requestContext, recovery: { ready: true }, busy: false, pending: false }; } };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, clearDisplay: () => {} }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const message = (id, extra = {}) => ({ id, subject: `Subject ${id}`, body: `Body ${id}`, from_user_id: "owner", from_name: "Olive Owner",
  visibility: "direct", created_at: "2026-11-01", attachments: [], read_by: [], ...extra });

function serve({ conversation, inbox = [message("other")] }) {
  api.get.mockImplementation((path) => {
    if (path === "/messages") return Promise.resolve({ data: inbox });
    if (path.endsWith("/conversation")) return conversation ? Promise.resolve({ data: conversation }) : Promise.reject({ response: { status: 404 } });
    return Promise.resolve({ data: [] });
  });
}

async function open(url) {
  await act(async () => {
    render(<MemoryRouter initialEntries={[url]}><Routes><Route path="/messaging" element={<Messaging />} /></Routes></MemoryRouter>);
  });
}

beforeEach(() => { jest.clearAllMocks(); api.post.mockResolvedValue({ data: {} }); });

test("the conversation named in the link opens above the inbox: the message and its replies, in order", async () => {
  serve({ conversation: { conversation_id: "root", messages: [message("root"), message("reply-1", { from_name: "Pat Parent" })] } });
  await open("/messaging?conversation=root");
  const panel = await screen.findByTestId("message-conversation");
  expect(api.get).toHaveBeenCalledWith("/messages/root/conversation", expect.objectContaining({ _expectedUser: "manager" }));
  expect(screen.getByTestId("conversation-message-row-root")).toHaveTextContent("Body root");
  expect(screen.getByTestId("conversation-message-row-reply-1")).toHaveTextContent("From Pat Parent");
  const rows = Array.from(panel.querySelectorAll("[data-testid^='conversation-message-row-']")).map(el => el.dataset.testid);
  expect(rows).toEqual(["conversation-message-row-root", "conversation-message-row-reply-1"]);
  expect(screen.getByTestId("message-row-other")).toBeInTheDocument();            // the inbox stays below
  expect(screen.getByRole("heading", { name: "Conversation" })).toHaveFocus();
});

test("an id is sent encoded, never as a path", async () => {
  serve({ conversation: { conversation_id: "a/b", messages: [message("a/b")] } });
  await open("/messaging?conversation=a%2Fb");
  await screen.findByTestId("message-conversation");
  expect(api.get).toHaveBeenCalledWith("/messages/a%2Fb/conversation", expect.anything());
});

test("a conversation not shown here says so, without guessing why", async () => {
  serve({ conversation: null });
  await open("/messaging?conversation=elsewhere");
  expect(await screen.findByTestId("message-conversation-unavailable")).toHaveTextContent("This conversation is not available here.");
  expect(screen.queryByTestId("conversation-message-row-elsewhere")).not.toBeInTheDocument();
  expect(screen.getByTestId("message-row-other")).toBeInTheDocument();
});

test("without a conversation in the link the page is the inbox alone", async () => {
  serve({});
  await open("/messaging");
  expect(await screen.findByTestId("message-row-other")).toBeInTheDocument();
  expect(screen.queryByTestId("message-conversation")).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([p]) => p.endsWith("/conversation"))).toHaveLength(0);
});

test("Show all messages closes it; acknowledging inside it reads the conversation again", async () => {
  serve({ conversation: { conversation_id: "root", messages: [message("root")] } });
  await open("/messaging?conversation=root");
  await screen.findByTestId("conversation-message-row-root");
  await userEvent.click(screen.getByTestId("conversation-message-ack-root"));
  expect(api.post).toHaveBeenCalledWith("/messages/root/read", { expected_version: 1 }, expect.anything());
  await act(async () => {});
  expect(api.get.mock.calls.filter(([p]) => p === "/messages/root/conversation").length).toBeGreaterThanOrEqual(2);
  await userEvent.click(screen.getByTestId("message-conversation-close"));
  expect(screen.queryByTestId("message-conversation")).not.toBeInTheDocument();
});

test("a locked session clears the conversation with the inbox and reads nothing more", async () => {
  serve({ conversation: { conversation_id: "root", messages: [message("root")] } });
  await open("/messaging?conversation=root");
  await screen.findByTestId("conversation-message-row-root");
  const reads = api.get.mock.calls.length;
  await act(async () => { mockDraft.onLock(); });
  expect(screen.queryByTestId("message-conversation")).not.toBeInTheDocument();
  expect(screen.queryByText("Body root")).not.toBeInTheDocument();
  expect(screen.queryByTestId("message-row-other")).not.toBeInTheDocument();
  expect(api.get.mock.calls.length).toBe(reads);
});
