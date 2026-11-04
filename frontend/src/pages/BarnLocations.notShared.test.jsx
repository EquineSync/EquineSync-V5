// The menu now takes owners and guardians here, and the server refuses them until the barn publishes the board. That isn't a fault.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BarnLocations from "./BarnLocations";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner", barn_id: "b" } }) }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../hooks/useOperationalRecovery", () => () => ({ capture: () => () => true, requestConfig: undefined, busy: false, recovery: {} }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

test("an owner at a barn that hasn't published sees that said plainly, with nothing to copy", async () => {
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: "Barn location sharing is not enabled" } } });
  render(<MemoryRouter><BarnLocations /></MemoryRouter>);
  expect(await screen.findByTestId("barn-locations-not-shared")).toHaveTextContent("Your barn hasn't shared this yet");
  expect(screen.queryByText("Location board unavailable")).toBeNull();
  expect(screen.queryByTestId("barn-locations-copy")).toBeNull();
});

test("a real failure still reads as one", async () => {
  api.get.mockRejectedValue({ response: { status: 500, data: { detail: "Server error" } } });
  render(<MemoryRouter><BarnLocations /></MemoryRouter>);
  expect(await screen.findByText("Location board unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("barn-locations-not-shared")).toBeNull();
});
