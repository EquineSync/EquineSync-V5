import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import routes from "./__fixtures__/owner_conversation_routes.json";

// Real route answers (backend/tests/test_owner_conversations.py keeps this file true), so a change of shape fails there.
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-a" } }));
let mockRestore = null;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => {
  const React = require("react");
  React.useEffect(() => { if (mockRestore) options.onRestore(mockRestore); }, []);
  return { ready: true, status: "ready", preserve: async () => {}, complete: async () => {}, guardLocalLeave: value => value };
} }));
import OwnerConversationStart from "./OwnerConversationStart";
import { api } from "../lib/api";

const contact = routes.recipients.contacts.find(item => item.relation === "trainer");
const request = { _expectedUser: "owner-1", _expectedBarn: "barn-a" };
const answers = () => api.get.mockImplementation(async path => {
  if (path === "/messages/owner-conversations/horses") return { data: routes.horses };
  if (path === "/messages/owner-conversations/recipients") return { data: routes.recipients };
  throw new Error("Unexpected GET " + path);
});
const show = onStarted => render(<MemoryRouter><OwnerConversationStart request={request} onStarted={onStarted} /></MemoryRouter>);
const fill = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Start a conversation" }));
  fireEvent.change(await screen.findByRole("combobox", { name: "Horse care context" }), { target: { value: routes.recipients.horse.id } });
  fireEvent.click(await screen.findByRole("checkbox", { name: new RegExp(contact.name) }));
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Saturday" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Can the lesson move?" } });
};

beforeEach(() => { jest.clearAllMocks(); mockRestore = null; answers(); });

test("nothing shows while the server says no, or with no horse to write about", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { unmount } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await act(async () => {});
  expect(screen.queryByTestId("owner-conversation-start")).toBeNull();
  unmount();
  api.get.mockResolvedValue({ data: { horses: [], truncated: false } });
  show();
  await act(async () => {});
  expect(screen.queryByTestId("owner-conversation-start")).toBeNull();
});

test("a check that merely failed offers a retry, and breaks nothing", async () => {
  api.get.mockImplementation(() => { throw new Error("Network Error"); });
  show();
  const again = await screen.findByRole("button", { name: "Try again" });
  answers();
  fireEvent.click(again);
  expect(await screen.findByRole("button", { name: "Start a conversation" })).toBeInTheDocument();
});

test.each([403, 404])("a %i shows nothing at all, so an owner with the switch off sees no change", async status => {
  api.get.mockRejectedValue({ response: { status } });
  show();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await act(async () => {});
  expect(screen.queryByTestId("owner-conversation-unchecked")).toBeNull();
  expect(screen.queryByTestId("owner-conversation-start")).toBeNull();
});

test("an owner chooses a horse and a person, and exactly that is sent", async () => {
  const onStarted = jest.fn();
  api.post.mockResolvedValue({ data: routes.sent });
  show(onStarted);
  await fill();
  expect(screen.queryByRole("option", { name: "General message" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [path, body] = api.post.mock.calls[0];
  expect(path).toBe("/messages/owner-conversations");
  expect(body).toEqual({ request_id: expect.any(String), horse_id: routes.recipients.horse.id, selected_recipient_ids: [contact.user_id],
    recipient_context_version: routes.recipients.context_version, subject: "Saturday", body: "Can the lesson move?" });
  expect(await screen.findByRole("link", { name: "Open the conversation" })).toHaveAttribute("href", expect.stringContaining(encodeURIComponent(routes.sent.id)));
  expect(onStarted).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("owner-conversation-form")).toBeNull();
});

test("the box asks for a person before it sends anything", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Start a conversation" }));
  fireEvent.change(await screen.findByLabelText("Subject"), { target: { value: "Saturday" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Can the lesson move?" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Choose a horse and who this goes to.");
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused send keeps the words and reads the contacts again", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "Care contacts changed. Review the current recipients before sending; your draft remains held." } } });
  show();
  await fill();
  const reads = () => api.get.mock.calls.filter(([path]) => path.endsWith("/recipients")).length;
  const before = reads();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Care contacts changed.");
  await waitFor(() => expect(reads()).toBeGreaterThan(before));
  expect(screen.getByLabelText("Message")).toHaveValue("Can the lesson move?");
});

test("a lost answer is checked by receipt, never sent again", async () => {
  api.post.mockRejectedValue(new Error("Network Error"));
  show();
  await fill();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  const check = await screen.findByRole("button", { name: "Check the sent message" });
  api.get.mockImplementation(async path => {
    if (path.startsWith("/messages/send-receipts/")) return { data: { state: "completed", result: { id: routes.sent.id } } };
    if (path.endsWith("/recipients")) return { data: routes.recipients };
    return { data: routes.horses };
  });
  fireEvent.click(check);
  expect(await screen.findByRole("link", { name: "Open the conversation" })).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a saved draft opens the box by itself", async () => {
  mockRestore = { form: { subject: "Saturday", body: "Held words" }, pendingCreate: null };
  show();
  expect(await screen.findByLabelText("Message")).toHaveValue("Held words");
});
