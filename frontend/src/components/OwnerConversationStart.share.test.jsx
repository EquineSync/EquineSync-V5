// FF-27 D5 (PROVIDER_FEATURES=directory_shares): an adult owner's Share link opens their new-conversation box with the
// listing attached. The route refuses fields it doesn't know, so the id goes only while attached.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import routes from "./__fixtures__/owner_conversation_routes.json";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-a" } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => (
  { ready: true, status: "ready", preserve: async () => {}, complete: async () => {}, guardLocalLeave: value => value }) }));
import OwnerConversationStart from "./OwnerConversationStart";
import { api } from "../lib/api";

const LID = "pls_0123456789abcdef01234567";
const LISTING = { listing_id: LID, category: "farrier", display_name: "Steady Shoeing" };
const contact = routes.recipients.contacts.find(item => item.relation === "trainer");
const request = { _expectedUser: "owner-1", _expectedBarn: "barn-a" };

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.search}</output>;
}
const show = (entry = { pathname: "/messaging", search: `?share=${LID}`, state: { sharedListing: LISTING } }) => render(
  <MemoryRouter initialEntries={[entry]}><OwnerConversationStart request={request} onStarted={() => {}} /><Where /></MemoryRouter>);
const fill = async () => {
  fireEvent.change(await screen.findByRole("combobox", { name: "Horse care context" }), { target: { value: routes.recipients.horse.id } });
  fireEvent.click(await screen.findByRole("checkbox", { name: new RegExp(contact.name) }));
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Saturday" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Could we try this farrier?" } });
};
const exactly = extra => ({ request_id: expect.any(String), horse_id: routes.recipients.horse.id, selected_recipient_ids: [contact.user_id],
  recipient_context_version: routes.recipients.context_version, subject: "Saturday", body: "Could we try this farrier?", ...extra });

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async path => {
    if (path === "/messages/owner-conversations/horses") return { data: routes.horses };
    if (path === "/messages/owner-conversations/recipients") return { data: routes.recipients };
    throw new Error("Unexpected GET " + path);
  });
  api.post.mockResolvedValue({ data: routes.sent });
});

test("a Share link opens the box with the listing, and the send carries its id", async () => {
  show();
  const draft = await screen.findByTestId("owner-conversation-shared-listing");
  expect(draft).toHaveTextContent("Steady Shoeing");
  expect(draft).toHaveTextContent("Farrier");
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();   // the listing is removed, never closed away
  await fill();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toEqual(exactly({ shared_listing_id: LID }));
  expect(await screen.findByRole("link", { name: "Open the conversation" })).toBeInTheDocument();
  expect(screen.queryByTestId("owner-conversation-shared-listing")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/messaging$/));
});

test("removed, exactly the conversation is sent", async () => {
  show();
  fireEvent.click(within(await screen.findByTestId("owner-conversation-shared-listing")).getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/messaging$/));
  await fill();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toEqual(exactly({}));
});

test("without a Share link the box stays closed until asked", async () => {
  show({ pathname: "/messaging", search: "" });
  expect(await screen.findByRole("button", { name: "Start a conversation" })).toBeInTheDocument();
  expect(screen.queryByTestId("owner-conversation-form")).toBeNull();
});
