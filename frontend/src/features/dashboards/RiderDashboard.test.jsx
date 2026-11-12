// B7-5: the rider's Home in the menu is this page, so this is where a minor's own lists have to be.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("./PersonalDashboard", () => ({ __esModule: true, default: () => <div data-testid="personal" /> }));
jest.mock("../../components/TackSetupsCard", () => ({ SharedTackSetupsCard: () => null }));
jest.mock("../../components/TackLoansCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../../components/MinorRiderLists", () => ({ __esModule: true, default: () => <div data-testid="minor-lists" /> }));
jest.mock("../../components/LeasedHorseMedications", () => ({ __esModule: true, default: () => <div data-testid="leased-meds" /> }));
import RiderDashboard from "./RiderDashboard";

test("the rider's dashboard carries a minor's lists", () => {
  render(<RiderDashboard />);
  expect(screen.getByTestId("minor-lists")).toBeInTheDocument();
  expect(screen.getByTestId("personal")).toBeInTheDocument();
});

test("the rider's dashboard carries a lessee's medication lists (founder answer 11)", () => {
  render(<RiderDashboard />);
  expect(screen.getByTestId("leased-meds")).toBeInTheDocument();
});
