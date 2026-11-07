// FF-07-R009: the Transfers page has a way home and back, keeps them when a read fails, and narrows to one horse
// when the horse's page links here.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr-1", role: "barn_manager", barn_id: "b1" } }) }));
import { api } from "../lib/api";
import HorseTransfers from "./HorseTransfers";

const mount = (path = "/horse-transfers") => render(<MemoryRouter initialEntries={[path]}><HorseTransfers /></MemoryRouter>);

afterEach(() => { jest.clearAllMocks(); });

test("a failed read keeps the heading, a link to the feature's home and the reason", async () => {
  api.get.mockImplementation((url) => url === "/horse-transfers/pending"
    ? Promise.reject({ response: { status: 500, data: { detail: "Transfers could not be read." } } })
    : Promise.resolve({ data: {} }));
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("Transfers could not be read.");
  expect(screen.getByRole("heading", { name: "Pending transfers" })).toBeInTheDocument();
  expect(screen.getByTestId("feature-home-title")).toHaveAttribute("href", "/horse-transfers");
});

test("opened for one horse, it asks for that horse's transfers and says so, with a way to see them all", async () => {
  api.get.mockImplementation((url) => url === "/horse-transfers/pending"
    ? Promise.resolve({ data: { items: [{ id: "t1", horse_id: "h1", horse_name: "Bella", status: "pending_acceptance" }] } })
    : Promise.resolve({ data: {} }));
  mount("/horse-transfers?horse_id=h1");
  expect(await screen.findByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only. Show every transfer");
  expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", { params: { horse_id: "h1" } });
  // "Show every transfer" stays in the app and asks again, unfiltered.
  fireEvent.click(screen.getByText("Show every transfer"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", undefined));
  expect(screen.queryByTestId("horse-transfers-filter")).toBeNull();
});

test("opened from the menu, it asks for every transfer", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", undefined));
  expect(screen.queryByTestId("horse-transfers-filter")).toBeNull();
});
