// FF-27 D5 (PROVIDER_FEATURES=directory_shares): a Share link from the directory attaches the listing to a new message;
// the message carries its id only while attached, and each message reads the listing as the server shows it now.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import Messaging from "./Messaging";
import { api } from "../lib/api";

const mockOptions = [];
const mockPreserve = jest.fn();
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: () => {} }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => { mockOptions.push(options); return { ready: true, status: "account", preserve: mockPreserve, complete: jest.fn().mockResolvedValue(true) }; } }));
jest.mock("../components/MessageOutcomes", () => () => null);

const LID = "pls_0123456789abcdef01234567";
const LISTING = { listing_id: LID, category: "vet", display_name: "Bluegrass Equine Vet", services: ["Lameness exams"] };
// core/directory_shares.card: what each reader is shown (backend/tests/test_ff27_d5_directory_shares.py pins it).
const SHOWN = { state: "shown", ...LISTING };
const HIDDEN = { state: "hidden", message: "This listing is no longer in the directory." };
const base = { visibility: "staff_only", from_name: "Sam Trainer", created_at: "2026-12-24T10:00:00Z", subject: "A vet for Halo", body: "This is who we use." };
let inbox;

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.search}</output>;
}
const show = (entry = { pathname: "/messaging", search: `?share=${LID}`, state: { sharedListing: LISTING } }) =>
  render(<MemoryRouter initialEntries={[entry]}><Messaging /><Where /></MemoryRouter>);
const fill = () => {
  fireEvent.change(screen.getByPlaceholderText("Subject"), { target: { value: "A vet for Halo" } });
  fireEvent.change(screen.getByPlaceholderText("Message…"), { target: { value: "This is who we use." } });
};

beforeEach(() => {
  jest.clearAllMocks(); mockOptions.length = 0; inbox = [];
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts" ? { horses: [] }
    : path === "/messages" ? inbox : [] }));
  api.post.mockResolvedValue({ data: { id: "message-1" } });
  mockPreserve.mockResolvedValue(true);
});

test("a Share link attaches the listing, and the send carries its id", async () => {
  show();
  const draft = await screen.findByTestId("message-shared-listing-draft");
  expect(draft).toHaveTextContent("Shared Listing");
  expect(draft).toHaveTextContent("Bluegrass Equine Vet");
  expect(draft).toHaveTextContent("Vet");
  fill();
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages", expect.objectContaining({
    subject: "A vet for Halo", shared_listing_id: LID }), expect.anything()));
  // Sent: the listing goes from the composer and from the address, so a reload doesn't attach it again.
  await waitFor(() => expect(screen.queryByTestId("message-shared-listing-draft")).toBeNull());
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/messaging$/));
});

test("removed, the send carries no listing and the address loses it", async () => {
  show();
  fireEvent.click(within(await screen.findByTestId("message-shared-listing-draft")).getByRole("button", { name: "Remove" }));
  expect(screen.queryByTestId("message-shared-listing-draft")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/messaging$/));
  fill();
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("shared_listing_id");
});

test("the draft written before the send never holds the listing", async () => {
  show();
  await screen.findByTestId("message-shared-listing-draft");
  fill();
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(mockPreserve).toHaveBeenCalled();
  for (const [saved] of mockPreserve.mock.calls) expect(JSON.stringify(saved)).not.toContain(LID);
});

test("followed after a reload, the listing is named generally and still sent", async () => {
  show({ pathname: "/messaging", search: `?share=${LID}` });
  expect(await screen.findByTestId("message-shared-listing-draft")).toHaveTextContent("A directory listing");
  fill();
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post.mock.calls[0][1].shared_listing_id).toBe(LID));
});

test("a link that can't name a listing attaches nothing", async () => {
  for (const search of ["?share=pls_nope", `?share=${LID}&share=${LID}`, "?share=", ""]) {
    const { unmount } = show({ pathname: "/messaging", search });
    await screen.findByTestId("message-form");
    expect(screen.queryByTestId("message-shared-listing-draft")).toBeNull();
    unmount();
  }
});

test("each message shows its shared listing as the server reads it now", async () => {
  inbox = [{ ...base, id: "m1", shared_listing: SHOWN }, { ...base, id: "m2", shared_listing: HIDDEN }, { ...base, id: "m3" }];
  show({ pathname: "/messaging", search: "" });
  const card = await screen.findByTestId("message-shared-listing-m1");
  expect(card).toHaveTextContent("Bluegrass Equine Vet");
  expect(card).toHaveTextContent("Services: Lameness exams");
  expect(screen.getByTestId("message-shared-listing-m2")).toHaveTextContent("This listing is no longer in the directory.");
  expect(screen.queryByTestId("message-shared-listing-m3")).toBeNull();
  expect(screen.getByTestId("message-row-m3")).toHaveTextContent("This is who we use.");
});

test("outside a router the page reads as before", async () => {
  await act(async () => { render(<Messaging />); });
  expect(screen.queryByTestId("message-shared-listing-draft")).toBeNull();
});
