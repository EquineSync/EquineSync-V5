// FF-37-R003 PR 2 (FACILITY_FEATURES=drylot_kind): the locations card names a dry lot in words, in its list and its kinds.
import React from "react";
import { render, screen, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import FacilityLocationsCard from "./FacilityLocationsCard";

const caps = { enabled: true, can_list: true, can_manage: true, kinds: ["stall", "pasture", "drylot"], statuses: ["active"] };

test("a dry lot reads as dry lot, never drylot", async () => {
  api.get.mockResolvedValue({ data: [{ id: "d", name: "Back Lot", kind: "drylot", parent_id: null, capacity: 3, status: "active", version: 1 }] });
  render(<FacilityLocationsCard caps={caps} canManage />);
  expect(await screen.findByTestId("location-Back Lot")).toHaveTextContent("dry lot · holds 3");
  const kind = screen.getByLabelText("Kind");
  expect(within(kind).getByRole("option", { name: "dry lot" })).toHaveValue("drylot");
  expect(screen.queryByText(/drylot/)).toBeNull();
});
