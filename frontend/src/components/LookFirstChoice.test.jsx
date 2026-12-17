import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import LookFirstChoice from "./LookFirstChoice";
import { api } from "../lib/api";

let mockUser;
const mockRefreshMe = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefreshMe }) }));
jest.mock("../lib/api", () => ({ api: { put: jest.fn() } }));

const onTry = jest.fn();
beforeEach(() => { mockUser = { id: "u1", choose_look: true }; [api.put, mockRefreshMe, onTry].forEach((f) => f.mockReset()); sessionStorage.clear(); });
const pick = (name) => screen.getByRole("radio", { name: new RegExp(`^${name}`) });
const open = () => render(<LookFirstChoice onTry={onTry} />);

test("the looks are shown with lilac picked, and nothing is saved until the button is pressed", () => {
  open();
  expect(screen.getByRole("dialog", { name: "Choose your colors" })).toBeInTheDocument();
  expect(screen.getAllByRole("radio").map((r) => r.value)).toEqual(["lilac", "blue-grey", "lagoon"]);
  expect(pick("Lilac")).toBeChecked();
  expect(screen.getByRole("button")).toHaveTextContent("Use Lilac");
  fireEvent.click(pick("Lagoon"));
  expect(onTry).toHaveBeenLastCalledWith("lagoon");
  expect(screen.getByRole("button")).toHaveTextContent("Use Lagoon");
  expect(api.put).not.toHaveBeenCalled();
});

test("the button saves the picked look once, reads the account again and closes", async () => {
  let finish;
  api.put.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  mockRefreshMe.mockResolvedValue({ id: "u1", app_look: "lagoon" });
  open();
  fireEvent.click(pick("Lagoon"));
  fireEvent.click(screen.getByRole("button", { name: "Use Lagoon" }));
  fireEvent.click(screen.getByRole("button", { name: "Saving…" }));
  fireEvent.click(pick("Blue-gray"));
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  expect(pick("Lagoon")).toBeChecked();
  await act(async () => { finish({ data: { app_look: "lagoon" } }); });
  expect(api.put.mock.calls).toEqual([["/account/look", { look: "lagoon" }, { timeout: 15000 }]]);
  expect(mockRefreshMe).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(onTry).toHaveBeenLastCalledWith("lagoon");
});

test("a save that fails says so, stays open, and can be tried again or left", async () => {
  api.put.mockRejectedValue({ response: { status: 503 } });
  open();
  fireEvent.click(screen.getByRole("button", { name: "Use Lilac" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Your colors were not saved. Try again."));
  expect(mockRefreshMe).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Use Lilac" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Not now" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("saved, but the account is slow to read again: it closes and the saved look stays on screen", async () => {
  api.put.mockResolvedValue({ data: {} });
  mockRefreshMe.mockReturnValue(new Promise(() => {}));
  const { unmount } = open();
  fireEvent.click(pick("Lagoon"));
  fireEvent.click(screen.getByRole("button", { name: "Use Lagoon" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  unmount();
  expect(onTry).toHaveBeenLastCalledWith("lagoon");
  expect(onTry).not.toHaveBeenCalledWith(null);
});

test("Escape saves nothing and puts the account's look back", () => {
  open();
  fireEvent.click(pick("Lagoon"));
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(onTry).toHaveBeenLastCalledWith(null);
  expect(api.put).not.toHaveBeenCalled();
});

test("after Escape the same person is not asked again this visit, and somebody else is", () => {
  const first = open();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  first.unmount();
  const second = open();
  expect(screen.queryByRole("dialog")).toBeNull();
  second.unmount();
  mockUser = { id: "u2", choose_look: true };
  open();
  expect(screen.getByRole("dialog")).toBeInTheDocument();
});
