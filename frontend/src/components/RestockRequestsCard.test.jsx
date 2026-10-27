// FF-24-R008 / QR-059: staff raise a need; the purchaser moves it along; nothing orders or changes stock.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import RestockRequestsCard from "./RestockRequestsCard";

beforeEach(() => jest.resetAllMocks());

test("renders nothing with the switch off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<RestockRequestsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("staff raise a request and the purchaser approves it by version", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, can_raise: true, can_purchase: true, unavailable: { stock_posting: "Received does not change stock." } }
    : url.endsWith("/people") ? [{ id: "groom-1", name: "Gina" }]
    : [{ id: "rst_1", item_label: "Shavings", status: "requested", version: 2, source: "threshold" }] }));
  api.post.mockResolvedValue({ data: {} });
  render(<RestockRequestsCard />);
  expect(await screen.findByTestId("restock-rst_1")).toHaveTextContent("from reorder level");
  fireEvent.change(screen.getByLabelText("What is needed"), { target: { value: "Broom" } });
  fireEvent.click(screen.getByText("Raise request"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/restock-requests", expect.objectContaining({ item_label: "Broom", kind: "supply" })));
  fireEvent.click(screen.getByText("Approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/restock-requests/rst_1/actions", { action: "approve", version: 2 }));
  expect(screen.getByTestId("restock-requests")).toHaveTextContent("Received does not change stock.");
});


test("a failed read says so instead of showing no requests", async () => {
  api.get.mockImplementation((url) => (url.endsWith("/capabilities")
    ? Promise.resolve({ data: { enabled: true, can_raise: true, can_purchase: false } }) : Promise.reject(new Error("down"))));
  render(<RestockRequestsCard />);
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.queryByText("No open requests.")).toBeNull();
});

test("the purchaser assigns a request and a decline needs a reason", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, can_raise: true, can_purchase: true } : url.endsWith("/people") ? [{ id: "groom-1", name: "Gina" }]
    : [{ id: "rst_1", item_label: "Shavings", status: "requested", version: 2 }] }));
  api.post.mockResolvedValue({ data: {} });
  window.prompt = jest.fn().mockReturnValueOnce("").mockReturnValueOnce("We have spares");
  render(<RestockRequestsCard />);
  fireEvent.change(await screen.findByLabelText("Assign Shavings"), { target: { value: "groom-1" } });
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/restock-requests/rst_1/actions", { action: "assign", version: 2, assignee_id: "groom-1" }));
  await waitFor(() => expect(screen.getByText("Decline")).not.toBeDisabled());
  fireEvent.click(screen.getByText("Decline"));
  expect(api.post).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.getByText("Decline")).not.toBeDisabled());
  fireEvent.click(screen.getByText("Decline"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/restock-requests/rst_1/actions", { action: "decline", version: 2, reason: "We have spares" }));
});
