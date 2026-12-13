import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import ArenaDecisionNotice from "./ArenaDecisionNotice";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

test("checking the original notice updates delivery independently of approval", async () => {
  const result = { id: "arena-request", status: "approved", notice_operation_id: "operation-1" };
  api.get.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
    data: { id: result.id, status: result.status, notice_status: "delivered" },
  });
  render(<ArenaDecisionNotice adapter="service_decision_portal" action="approve" result={result} />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("status")).toHaveTextContent("Request approved. In-app notice: Delivery is unconfirmed.");
  fireEvent.click(screen.getByRole("button", { name: "Check notice status" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Delivered to the requester."));
  expect(api.get.mock.calls).toEqual(Array(2).fill(["/arena-decision-notices/service_decision_portal/approve/operation-1"]));
});
