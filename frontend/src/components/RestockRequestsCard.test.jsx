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
  fireEvent.click(screen.getByText("Raise Request"));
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

const purchaser = (rows) => api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities")
  ? { enabled: true, can_raise: true, can_purchase: true } : url.endsWith("/people") ? [{ id: "groom-1", name: "Gina" }] : rows }));

test("the purchaser assigns a request, and a decline asks its reason on the page", async () => {
  purchaser([{ id: "rst_1", item_label: "Shavings", status: "requested", version: 2 }]);
  api.post.mockResolvedValue({ data: {} });
  window.prompt = jest.fn();
  render(<RestockRequestsCard />);
  fireEvent.change(await screen.findByLabelText("Assign Shavings"), { target: { value: "groom-1" } });
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/restock-requests/rst_1/actions", { action: "assign", version: 2, assignee_id: "groom-1" }));
  await waitFor(() => expect(screen.getByText("Decline")).not.toBeDisabled());
  fireEvent.click(screen.getByText("Decline"));
  const form = screen.getByTestId("restock-reason-rst_1");
  expect(screen.getByText("Decline Request")).toBeDisabled();   // no reason, nothing to send
  fireEvent.change(screen.getByLabelText("Why is this request declined?"), { target: { value: "  We have spares " } });
  fireEvent.click(screen.getByText("Decline Request"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/restock-requests/rst_1/actions", { action: "decline", version: 2, reason: "We have spares" }));
  await waitFor(() => expect(form).not.toBeInTheDocument());
  expect(window.prompt).not.toHaveBeenCalled();
});

test("cancelling an approved request asks its reason on the page, and Keep Request sends nothing", async () => {
  purchaser([{ id: "rst_2", item_label: "Fly spray", status: "approved", version: 3 }]);
  window.prompt = jest.fn();
  render(<RestockRequestsCard />);
  await screen.findByTestId("restock-rst_2");
  fireEvent.click(screen.getByText("Cancel"));
  fireEvent.change(screen.getByLabelText("Why is this request cancelled?"), { target: { value: "Backordered" } });
  fireEvent.click(screen.getByText("Keep Request"));
  expect(screen.queryByTestId("restock-reason-rst_2")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(window.prompt).not.toHaveBeenCalled();
});

test("a refused cancel keeps the reason that was typed", async () => {
  purchaser([{ id: "rst_2", item_label: "Fly spray", status: "ordered", version: 3 }]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { message: "This request changed. Review it first." } } } });
  const { toast } = require("sonner");
  render(<RestockRequestsCard />);
  await screen.findByTestId("restock-rst_2");
  fireEvent.click(screen.getByText("Cancel"));
  fireEvent.change(screen.getByLabelText("Why is this request cancelled?"), { target: { value: "Backordered" } });
  fireEvent.click(screen.getByText("Cancel Request"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This request changed. Review it first."));
  expect(screen.getByLabelText("Why is this request cancelled?")).toHaveValue("Backordered");
});

// Closed Requests: a second read with scope=all, declined and cancelled only, newest 10; the open list keeps its read.
const closedWorld = ({ all, fails = false } = {}) => api.get.mockImplementation((url, config) => {
  if (url.endsWith("/capabilities")) return Promise.resolve({ data: { enabled: true, can_raise: true, can_purchase: false } });
  if (config?.params?.scope === "all") return fails ? Promise.reject(new Error("down")) : Promise.resolve({ data: all });
  return Promise.resolve({ data: [{ id: "rst_open", item_label: "Shavings", status: "requested", version: 1 }] });
});

test("the closed list shows why each request was declined or cancelled", async () => {
  closedWorld({ all: [
    { id: "rst_open", item_label: "Shavings", status: "requested", version: 1 },
    { id: "rst_d", item_label: "Hay nets", status: "declined", decline_reason: "We have spares", updated_at: "2026-12-23T10:00:00Z" },
    { id: "rst_c", item_label: "Fly spray", status: "cancelled", cancel_reason: "Backordered", updated_at: "2026-12-22T10:00:00Z" },
    { id: "rst_r", item_label: "Wormer", status: "received", updated_at: "2026-12-21T10:00:00Z" },
  ] });
  render(<RestockRequestsCard />);
  const list = await screen.findByTestId("restock-closed");
  expect(list).toHaveTextContent("Closed Requests");
  expect(screen.getByTestId("restock-closed-reason-rst_d")).toHaveTextContent("Reason for declining: We have spares");
  expect(screen.getByTestId("restock-closed-reason-rst_c")).toHaveTextContent("Reason for cancelling: Backordered");
  expect(screen.getByTestId("restock-closed-rst_d")).toHaveTextContent("Declined");
  expect(screen.getByTestId("restock-closed-rst_c")).toHaveTextContent("Cancelled");
  expect(screen.queryByTestId("restock-closed-rst_r")).not.toBeInTheDocument();
  expect(screen.queryByTestId("restock-closed-rst_open")).not.toBeInTheDocument();
});

test("the open list keeps the default read, and the closed list shows the newest 10", async () => {
  const all = Array.from({ length: 12 }, (_, i) => ({ id: `rst_${i}`, item_label: `Item ${i}`, status: "declined",
    decline_reason: `Reason ${i}`, updated_at: `2026-12-${String(10 + i).padStart(2, "0")}T10:00:00Z` }));
  closedWorld({ all });
  render(<RestockRequestsCard />);
  await screen.findByTestId("restock-closed");
  expect(api.get).toHaveBeenCalledWith("/restock-requests");
  expect(api.get).toHaveBeenCalledWith("/restock-requests", { params: { scope: "all" } });
  expect(screen.getByTestId("restock-rst_open")).toBeInTheDocument();
  const shown = screen.getAllByTestId(/^restock-closed-rst_\d+$/).map((row) => row.dataset.testid);
  expect(shown).toHaveLength(10);
  expect(shown[0]).toBe("restock-closed-rst_11");
  expect(shown).not.toContain("restock-closed-rst_0");
  expect(shown).not.toContain("restock-closed-rst_1");
});

test("a closed list that can't be read says so, and the open list still shows", async () => {
  closedWorld({ fails: true });
  render(<RestockRequestsCard />);
  expect(await screen.findByTestId("restock-closed-error")).toHaveTextContent("Closed requests could not be loaded.");
  expect(screen.getByTestId("restock-rst_open")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
