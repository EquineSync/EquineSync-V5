import React from "react";
import { act, fireEvent, render as rtlRender, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import LookCard from "./LookCard";
import { api } from "../lib/api";

let mockUser;
const mockRefreshMe = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefreshMe }) }));
jest.mock("../lib/api", () => ({ api: { put: jest.fn() } }));

// The card links to Screens at Night, so it renders inside a router.
const render = (ui) => rtlRender(<MemoryRouter>{ui}</MemoryRouter>);

beforeEach(() => { mockUser = { id: "u1" }; api.put.mockReset(); mockRefreshMe.mockReset(); });
const pick = (name) => screen.getByRole("radio", { name: new RegExp(`^${name}`) });

test("the three looks are offered, starting on lilac", () => {
  render(<LookCard />);
  expect(screen.getAllByRole("radio").map((r) => r.value)).toEqual(["lilac", "blue-grey", "lagoon"]);
  expect(pick("Lilac")).toBeChecked();
});

test("choosing one saves it, reads the account again and says so", async () => {
  api.put.mockResolvedValue({ data: { app_look: "lagoon" } });
  mockRefreshMe.mockImplementation(async () => { mockUser = { id: "u1", app_look: "lagoon" }; return mockUser; });
  render(<LookCard />);
  fireEvent.click(pick("Lagoon"));
  expect(await screen.findByRole("status")).toHaveTextContent("Saving…");
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Your colors are now Lagoon."));
  expect(api.put).toHaveBeenCalledWith("/account/look", { look: "lagoon" });
  expect(pick("Lagoon")).toBeChecked();
});

test("a second choice waits for the first", async () => {
  let finish;
  api.put.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  mockRefreshMe.mockResolvedValue(null);
  render(<LookCard />);
  fireEvent.click(pick("Lagoon"));
  fireEvent.click(pick("Blue-gray"));
  expect(api.put).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: {} }); });
});

test("a save that fails leaves the current choice and says why", async () => {
  api.put.mockRejectedValue({ response: { status: 503 } });
  render(<LookCard />);
  fireEvent.click(pick("Blue-gray"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Your colors were not saved. Try again.");
  expect(pick("Lilac")).toBeChecked();
  expect(mockRefreshMe).not.toHaveBeenCalled();
});

test("saved, but the account could not be read again: it says when the colors will show", async () => {
  api.put.mockResolvedValue({ data: { app_look: "blue-grey" } });
  mockRefreshMe.mockResolvedValue(null);
  render(<LookCard />);
  fireEvent.click(pick("Blue-gray"));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved. Your new colors show the next time you open EquineSync."));
});

test("it links to the page on dimming the screen at night", () => {
  render(<LookCard />);
  expect(screen.getByRole("link", { name: "Dim your screen" })).toHaveAttribute("href", "/settings/screens-at-night");
});
