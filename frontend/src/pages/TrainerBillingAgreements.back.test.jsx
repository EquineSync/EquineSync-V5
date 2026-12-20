// FF-07-R009: Trainer agreements is a feature home, so a dashboard records it as an origin. Its "Back to Home" link goes
// back, not forward: the dashboard must not then offer Back to Trainer agreements.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import TrainerBillingAgreements from "./TrainerBillingAgreements";
import { PageHeader } from "../components/Primitives";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", barn_id: "barn", role: "trainer", minor_status: "adult" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true,
  preserve: jest.fn(async () => true), complete: jest.fn(async () => true) }) }));

const workspace = { programs: [], agreements: [], payers: [], beneficiaries: [], can_review: true };
const Home = () => <><PageHeader title="Trainer Home" /><Link to="/billing/trainer-agreements">Open agreements</Link></>;

beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockImplementation(async () => ({ data: workspace }));
});

test("Back to Home leaves Home with no Back to Trainer agreements", async () => {
  render(
    <MemoryRouter initialEntries={["/dashboard/trainer"]}>
      <NavigationOriginTracker identity="trainer:trainer" />
      <Routes>
        <Route path="/dashboard/trainer" element={<Home />} />
        <Route path="/billing/trainer-agreements" element={<TrainerBillingAgreements />} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText("Open agreements"));
  await screen.findByText("Recorded agreements");
  fireEvent.click(screen.getByRole("link", { name: "Back to Home" }));
  expect(await screen.findByText("Trainer Home")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});
