// B7-5: a minor rider with no horse reads their own tack and recurring orders on their dashboard, when there's something to read.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: () => null }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "rider" } }) }));
jest.mock("./OwnerTackCard", () => ({ OwnerTackCard: () => <div data-testid="tack" /> }));
jest.mock("./RecurringSuppliesCard", () => ({ RecurringOrdersCard: () => <div data-testid="orders" /> }));
import { api } from "../lib/api";
import MinorRiderLists from "./MinorRiderLists";

const serve = ({ caps = { enabled: true, read_only: true }, tack = [{ id: "t1" }], orders = [{ id: "o1" }] } = {}) =>
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? caps : url === "/owner-tack" ? tack : orders }));
const settled = async () => { await waitFor(() => expect(api.get).toHaveBeenCalled()); await new Promise((r) => setTimeout(r, 0)); };

beforeEach(() => { jest.resetAllMocks(); });

test("a minor sees the lists that have something on them", async () => {
  serve({ orders: [] });
  render(<MinorRiderLists />);
  expect(await screen.findByTestId("tack")).toBeInTheDocument();
  await settled();
  expect(screen.queryByTestId("orders")).not.toBeInTheDocument();
});

test("both lists show when both have something", async () => {
  serve();
  render(<MinorRiderLists />);
  expect(await screen.findByTestId("tack")).toBeInTheDocument();
  expect(await screen.findByTestId("orders")).toBeInTheDocument();
});

test.each([[{ enabled: true, read_only: false }, "an adult rider"], [{ enabled: false }, "with the switches off"]])("%j: nothing shows and no list is read (%s)", async (caps) => {
  serve({ caps });
  const { container } = render(<MinorRiderLists />);
  await settled();
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalledWith("/owner-tack");
  expect(api.get).not.toHaveBeenCalledWith("/recurring-orders");
});

test("a list that can't be read shows nothing and leaves the other", async () => {
  api.get.mockImplementation((url) => {
    if (url.endsWith("/capabilities")) return Promise.resolve({ data: { enabled: true, read_only: true } });
    return url === "/owner-tack" ? Promise.reject(new Error("offline")) : Promise.resolve({ data: [{ id: "o1" }] });
  });
  render(<MinorRiderLists />);
  expect(await screen.findByTestId("orders")).toBeInTheDocument();
  expect(screen.queryByTestId("tack")).not.toBeInTheDocument();
});
