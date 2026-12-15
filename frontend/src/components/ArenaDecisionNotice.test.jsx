import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ArenaDecisionNotice from "./ArenaDecisionNotice";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

const result = { id: "arena-request", status: "approved", notice_operation_id: "operation-1" };
const path = "/arena-decision-notices/service_decision_portal/approve/operation-1";
const receipt = notice_status => ({ data: { id: result.id, status: result.status, notice_status } });
const show = () => render(<ArenaDecisionNotice adapter="service_decision_portal" action="approve" result={result} />);

test("once a read says notices were on, a later failed or unconfirmed check says delivery is unconfirmed", async () => {
  api.get.mockResolvedValueOnce(receipt("delivered")).mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(receipt("failed")).mockResolvedValueOnce(receipt("unknown"));
  show();
  const status = text => waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Request approved. In-app notice: " + text));
  const check = () => fireEvent.click(screen.getByRole("button", { name: "Check notice status" }));
  await status("Delivered to the requester.");
  check();
  await status("Delivery is unconfirmed.");
  check();
  await status("Delivery failed.");
  check();
  await status("Delivery is unconfirmed.");
  expect(api.get.mock.calls).toEqual(Array(4).fill([path]));
});

test("a first read that cannot confirm delivery says so, and can be checked again", async () => {
  api.get.mockResolvedValueOnce(receipt("unknown")).mockResolvedValueOnce(receipt("delivered"));
  show();
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Request approved. In-app notice: Delivery is unconfirmed."));
  expect(screen.queryByRole("button", { name: "Retry failed notice" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check notice status" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Request approved. In-app notice: Delivered to the requester."));
  expect(api.get.mock.calls).toEqual(Array(2).fill([path]));
});

test.each([
  ["before the first read answers", () => new Promise(() => {})],
  ["when notices were off", () => Promise.resolve(receipt("off"))],
  ["when the first read fails", () => Promise.reject(new Error("offline"))],
  ["when the receipt is for another decision", () => Promise.resolve({ data: { ...receipt("delivered").data, status: "declined" } })],
])("nothing about notices shows %s", async (_case, read) => {
  api.get.mockImplementationOnce(read);
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(path));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(container).toBeEmptyDOMElement();
});
