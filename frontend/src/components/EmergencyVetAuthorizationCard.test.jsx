// G1 WS-E (HLF-116): the owner sets the authorization; staff read the summary.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import EmergencyVetAuthorizationCard, { authorizationSummary } from "./EmergencyVetAuthorizationCard";

test("the owner sets an amount and conditions", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: false } });
  api.put.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 2500, currency: "USD", call_owner_first: true, conditions: "Colic", updated_at: "2026-09-23", updated_by_name: "Olive" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("No emergency authorization on file");
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  fireEvent.change(screen.getByTestId("emergency-authorization-amount"), { target: { value: "2500" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-conditions"), { target: { value: "Colic" } });
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/horses/h1/emergency-authorization", expect.objectContaining({ authorized: true, max_amount: "2500", conditions: "Colic", call_owner_first: true })));
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("Authorized up to USD 2,500, try the owner first · Colic");
});

test("staff see the summary and no edit control; the summary reads the three states", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: false, set: true, authorized: false } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("has not authorized treatment");
  expect(screen.queryByTestId("emergency-authorization-edit")).not.toBeInTheDocument();
  expect(authorizationSummary({ set: true, authorized: true, max_amount: 800, currency: "USD", call_owner_first: false })).toBe("Authorized up to USD 800, no need to reach the owner first");
});
