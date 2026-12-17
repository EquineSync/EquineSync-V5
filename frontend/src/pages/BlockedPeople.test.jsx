// FF-28-R008: the people you've blocked in your active barn (/settings/blocked-people), against the shapes
// GET /contact-blocks and DELETE /contact-blocks/{id} return (core/contact_block_routes.py).
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BlockedPeople from "./BlockedPeople";
import { api } from "../lib/api";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), delete: jest.fn() } };
});
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const LIST = "/contact-blocks";
const block = (over = {}) => ({ id: "cb_1", name: "Pat Peer", blocked_at: "2026-12-07T10:00:00+00:00", in_effect: true, ...over });
const listed = (blocks, extra = {}) => ({ data: { blocks, complete: true, barn: "Synthetic barn", ...extra } });
const refused = (status, detail) => Object.assign(new Error("refused"), { response: { status, data: detail ? { detail } : {} } });
const settle = async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };
const show = async () => {
  render(<MemoryRouter><BlockedPeople /></MemoryRouter>);
  await settle();
};
const row = (name) => screen.getByRole("listitem", { name });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u-owner", role: "horse_owner", minor_status: "adult" };
});

test("it names the barn it lists, and each block says who, when, and in words whether it applies now", async () => {
  api.get.mockResolvedValue(listed([block(), block({ id: "cb_2", name: "Tess Trainer", in_effect: false })]));
  await show();
  expect(api.get).toHaveBeenCalledWith(LIST);
  expect(screen.getByRole("heading", { name: "People you've blocked in Synthetic barn" })).toBeInTheDocument();
  const pat = row("Pat Peer");
  expect(within(pat).getByText("Blocked on Dec 7, 2026")).toBeInTheDocument();
  expect(within(pat).getByText("In effect")).toBeInTheDocument();
  expect(within(pat).getByText("Their messages and replies to you are refused.")).toBeInTheDocument();
  const tess = row("Tess Trainer");
  expect(within(tess).getByText("Not in effect now")).toBeInTheDocument();
  expect(within(tess).getByText("They now manage this barn, or train you or your horse, so their messages still reach "
    + "you. The block applies again if that ends.")).toBeInTheDocument();
  expect(within(pat).getByRole("button", { name: "Unblock Pat Peer" })).toBeInTheDocument();
});

test("with nobody blocked, it says so for this barn and how blocking starts", async () => {
  api.get.mockResolvedValue(listed([]));
  await show();
  expect(screen.getByText("You haven't blocked anyone in Synthetic barn. To block someone, open a message they sent "
    + "you in Messages.")).toBeInTheDocument();
});

test("a list cut short says it shows only the most recent blocks", async () => {
  api.get.mockResolvedValue(listed([block()], { complete: false }));
  await show();
  expect(screen.getByText("Only your 500 most recent blocks are shown here.")).toBeInTheDocument();
});

test("unblocking removes the block, reads the list again, and says so where focus moves", async () => {
  api.get.mockResolvedValueOnce(listed([block()])).mockResolvedValueOnce(listed([]));
  api.delete.mockResolvedValue({ data: { unblocked: true } });
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Unblock Pat Peer" })); });
  expect(api.delete).toHaveBeenCalledWith("/contact-blocks/cb_1");
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByText("Pat Peer is unblocked.")).toHaveFocus();
  expect(screen.queryByRole("listitem", { name: "Pat Peer" })).not.toBeInTheDocument();
});

test("a refused unblock says why in the server's words, and the list is read again", async () => {
  api.get.mockResolvedValue(listed([block()]));
  api.delete.mockRejectedValue(refused(404, "This block isn't on your list."));
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Unblock Pat Peer" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("This block isn't on your list.");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("an unblock whose outcome isn't confirmed says to check the list, in the server's words", async () => {
  api.get.mockResolvedValue(listed([block()]));
  api.delete.mockRejectedValue(refused(503, { code: "CONTACT_BLOCK_UNCONFIRMED",
    message: "We couldn't confirm that change. Check your blocked list before trying again." }));
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Unblock Pat Peer" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("We couldn't confirm that change. Check your blocked list before trying again.");
});

test("an unblock is sent once, however often it's pressed", async () => {
  let finish;
  api.get.mockResolvedValue(listed([block()]));
  api.delete.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  await show();
  const button = screen.getByRole("button", { name: "Unblock Pat Peer" });
  fireEvent.click(button);
  fireEvent.click(button);
  expect(api.delete).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: { unblocked: true } }); });
});

test.each([
  [404, undefined, "Blocking isn't available here."],
  [403, "Blocking is available to adult accounts.", "Blocking is available to adult accounts."],
])("a list answered %i says so in words, with no list", async (status, detail, said) => {
  api.get.mockRejectedValue(refused(status, detail));
  await show();
  expect(screen.getByText(said)).toBeInTheDocument();
  expect(screen.queryByRole("list")).not.toBeInTheDocument();
});

test("a list that couldn't be read says so, and can be read again", async () => {
  api.get.mockRejectedValueOnce(refused(503)).mockResolvedValueOnce(listed([block()]));
  await show();
  expect(screen.getByRole("alert")).toHaveTextContent("Your blocked list couldn't be loaded.");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Try again" })); });
  expect(row("Pat Peer")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a minor's account is told blocking is for adults, and nothing is read", async () => {
  mockUser = { id: "u-teen", role: "rider", minor_status: "minor_13_to_17" };
  await show();
  expect(screen.getByText("Blocking is available to adult accounts.")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("under StrictMode's replayed effects the page shows the newest read's list", async () => {
  // CodeRabbit on #2071 (4954230757): the app renders in StrictMode (src/index.js), whose replay ran the page's cleanup
  // and left it loading. The replay's read is the one shown; the first, now obsolete, is dropped.
  let older;
  api.get.mockReturnValueOnce(new Promise((resolve) => { older = resolve; })).mockResolvedValueOnce(listed([block()]));
  render(<React.StrictMode><MemoryRouter><BlockedPeople /></MemoryRouter></React.StrictMode>);
  await settle();
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("listitem", { name: "Pat Peer" })).toBeInTheDocument();
  await act(async () => { older(listed([])); });
  expect(screen.queryByRole("listitem", { name: "Pat Peer" })).toBeInTheDocument();
});

test("a rider who records an adult birthdate here sees the list without leaving the page", async () => {
  // CodeRabbit on #2071 (4954230773): the birthdate prompt refreshes the account in place, so the page reads the list
  // then, and "for adult accounts" no longer covers it.
  mockUser = { id: "u-rider", role: "rider" };
  api.get.mockResolvedValue(listed([block()]));
  const view = render(<MemoryRouter><BlockedPeople /></MemoryRouter>);
  await settle();
  expect(screen.getByText("Blocking is available to adult accounts.")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
  mockUser = { id: "u-rider", role: "rider", birthdate: "1990-01-01", minor_status: "adult" };
  view.rerender(<MemoryRouter><BlockedPeople /></MemoryRouter>);
  await settle();
  expect(screen.queryByText("Blocking is available to adult accounts.")).not.toBeInTheDocument();
  expect(screen.queryByRole("listitem", { name: "Pat Peer" })).toBeInTheDocument();
});

test("a confirmed unblock takes its row away even when the list can't be read again, and the list can be read again", async () => {
  // CodeRabbit on #2071 (4954230783): the page never says someone is unblocked beside their row still "In effect".
  const tess = block({ id: "cb_2", name: "Tess Trainer" });
  api.get.mockResolvedValueOnce(listed([block(), tess])).mockRejectedValueOnce(refused(503))
    .mockResolvedValueOnce(listed([tess]));
  api.delete.mockResolvedValue({ data: { unblocked: true } });
  await show();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Unblock Pat Peer" })); });
  expect(screen.queryByRole("listitem", { name: "Pat Peer" })).not.toBeInTheDocument();
  expect(screen.getByText("Pat Peer is unblocked.")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Your blocked list couldn't be loaded.");
  const retry = screen.queryByRole("button", { name: "Try again" });
  expect(retry).toBeInTheDocument();
  await act(async () => { fireEvent.click(retry); });
  expect(api.get).toHaveBeenCalledTimes(3);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("listitem", { name: "Tess Trainer" })).toBeInTheDocument();
});

test("the page links back to Settings", async () => {
  api.get.mockResolvedValue(listed([]));
  await show();
  expect(screen.getByRole("link", { name: "Back to Settings" })).toHaveAttribute("href", "/settings");
});
