// Founder B7 phase 1: a person's own tack list; the barn sees what is kept there, never the notes.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => "barn-1" } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner", barn_id: "barn-1" } }) }));
import { api } from "../lib/api";
import { ClientTackKeptHere, OwnerTackCard } from "./OwnerTackCard";

beforeEach(() => jest.resetAllMocks());
const CAPS = { enabled: true, categories: ["saddle", "bridle", "other"], conditions: ["good", "needs_repair"], may_see_barn_list: false };
const ITEM = { id: "otk_1", name: "Close-contact saddle", category: "saddle", condition: "good", kept_at_barn_id: null, version: 1 };

test("renders nothing with the switch off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<OwnerTackCard />);
  await act(async () => {});
  expect(container).toBeEmptyDOMElement();
});

test("an owner adds tack kept at this barn and moves an item here", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? CAPS : [ITEM] }));
  api.post.mockResolvedValue({ data: {} });
  api.patch.mockResolvedValue({ data: {} });
  render(<OwnerTackCard />);
  expect(await screen.findByTestId("owner-tack-otk_1")).toHaveTextContent("Kept with me");
  fireEvent.change(screen.getByLabelText("Tack item name"), { target: { value: "Spare bridle" } });
  fireEvent.change(screen.getByLabelText("Tack category"), { target: { value: "bridle" } });
  fireEvent.click(screen.getByTestId("owner-tack-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-tack", expect.objectContaining({
    name: "Spare bridle", category: "bridle", kept_at_barn_id: "barn-1", request_id: expect.stringMatching(/^tack-/) })));
  await waitFor(() => expect(screen.getByText("Keep at this barn")).not.toBeDisabled());  // the add has finished
  fireEvent.click(screen.getByText("Keep at this barn"));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/owner-tack/otk_1", { version: 1, kept_at_barn_id: "barn-1" }));
});

test("staff see client tack kept here with the owner's name", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { ...CAPS, may_see_barn_list: true }
    : [{ id: "otk_1", name: "Close-contact saddle", category: "saddle", condition: null, owner_name: "Dana" }] }));
  render(<ClientTackKeptHere />);
  expect(await screen.findByTestId("client-tack-kept-here")).toHaveTextContent("Close-contact saddle · saddle · condition not recorded · Dana");
});

test("the staff list is hidden from someone who may not see it", async () => {
  api.get.mockResolvedValue({ data: CAPS });
  const { container } = render(<ClientTackKeptHere />);
  await act(async () => {});
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalledWith("/owner-tack/kept-here");
});

test("loading is not announced as a failure", async () => {
  let release;
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: CAPS })
    : new Promise((resolve) => { release = () => resolve({ data: [] }); }));
  render(<OwnerTackCard />);
  expect(await screen.findByText("Loading your tack…")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
  await act(async () => release());
  expect(await screen.findByText("No tack recorded yet.")).toBeInTheDocument();
});

// Founder B7-5: a verified guardian manages a minor's list; the minor reads it.
test("a guardian switches to the minor's tack and adds to it", async () => {
  const caps = { ...CAPS, managed_minors: [{ user_id: "m1", name: "Riley" }] };
  api.get.mockImplementation((url, config) => Promise.resolve({ data: url.endsWith("/capabilities") ? caps
    : config?.params?.for_user_id === "m1" ? [{ ...ITEM, id: "otk_m", name: "Pony saddle" }] : [ITEM] }));
  api.post.mockResolvedValue({ data: {} });
  render(<OwnerTackCard />);
  expect(await screen.findByTestId("owner-tack-otk_1")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Whose tack"), { target: { value: "m1" } });
  expect(await screen.findByTestId("owner-tack-otk_m")).toHaveTextContent("Pony saddle");
  expect(screen.getByText("Riley's tack")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Tack item name"), { target: { value: "Pony bridle" } });
  fireEvent.click(screen.getByTestId("owner-tack-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-tack", expect.objectContaining({ name: "Pony bridle" }),
    { params: { for_user_id: "m1" } }));
});

test("a minor reads their own tack without controls to change it", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { ...CAPS, read_only: true } : [ITEM] }));
  render(<OwnerTackCard />);
  expect(await screen.findByTestId("owner-tack-otk_1")).toHaveTextContent("Close-contact saddle");
  expect(screen.getByText("Your guardian keeps this list for you.")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-tack-add")).toBeNull();
  expect(screen.queryByText("Remove")).toBeNull();
  expect(screen.queryByLabelText("Condition of Close-contact saddle")).toBeNull();
});
