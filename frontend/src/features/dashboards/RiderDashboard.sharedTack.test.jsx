import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import RiderDashboard from "./RiderDashboard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("./PersonalDashboard", () => () => null);
jest.mock("../../components/TackLoansCard", () => () => null);
jest.mock("../../components/MinorRiderLists", () => () => null);
jest.mock("../../components/LeasedHorseMedications", () => () => null);
jest.mock("../../components/EmergencyCareClauseApprovals", () => () => null);

test("the rider home distinguishes a failed shared setup read and recovers the permitted list", async () => {
  let listReads = 0;
  api.get.mockImplementation(async path => {
    if (path === "/tack-setups/capabilities") return { data: { enabled: true } };
    if (path !== "/tack-setups/shared") throw new Error("Unexpected read " + path);
    if (++listReads === 1) throw Object.assign(new Error("Synthetic outage"), { response: { status: 503 } });
    return { data: [{ id: "s1", horse_name: "Comet", name: "Schooling", items: [{ label: "Bridle", storage: "Hook 7" }] }] };
  });
  render(<MemoryRouter initialEntries={["/dashboard/rider"]}><Routes>
    <Route path="/dashboard/rider" element={<RiderDashboard />} />
  </Routes></MemoryRouter>);
  const problem = await screen.findByRole("alert");
  expect(problem).toHaveTextContent("Shared tack setups could not be loaded");
  expect(screen.queryByText(/Comet|Hook 7/)).toBeNull();
  fireEvent.click(within(problem).getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Comet: Schooling")).toBeVisible();
  expect(screen.getByText("Bridle — Hook 7")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(api.get.mock.calls.map(([path]) => path)).toEqual([
    "/tack-setups/capabilities", "/tack-setups/shared", "/tack-setups/shared",
  ]);
  expect(api.post).not.toHaveBeenCalled();
  expect(api.patch).not.toHaveBeenCalled();
});
