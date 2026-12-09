// FF-27-R004 wiring: the barn admin and manager landing page offers "Find a provider" only once
// GET /directory/providers?limit=1 answers with a list.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "facility-a" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "facility-a", full_name: "Synthetic Manager" } }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ eligible: false, usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({ __esModule: true, default: () => null, walkthroughSeen: () => true }));
jest.mock("../components/FacilityReadinessPanel", () => () => null);
jest.mock("../components/dashboard/SetupConciergeCard", () => () => null);

let directory;
const respond = () => api.get.mockImplementation(async (path, config) => {
  if (path === "/directory/providers") return directory(config);
  return { data: path === "/onboarding/progress" ? { completed: true, steps: {}, owner_needed: [] } : path === "/onboarding/steps" ? { steps: [] } : path === "/tasks" ? { items: [] } : {} };
});
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
beforeEach(() => { jest.clearAllMocks(); respond(); });

test("no link while the directory is switched off", async () => {
  directory = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  render(<MemoryRouter><Dashboard /></MemoryRouter>);
  await screen.findAllByText(/Synthetic|Good/);
  await settle();
  expect(api.get).toHaveBeenCalledWith("/directory/providers", expect.objectContaining({ params: { limit: 1 } }));
  expect(screen.queryByTestId("find-provider")).toBeNull();
});

test("the link to /directory shows once the directory answers", async () => {
  directory = () => Promise.resolve({ data: { items: [], next: null } });
  render(<MemoryRouter><Dashboard /></MemoryRouter>);
  expect(await screen.findByTestId("find-provider-link")).toHaveAttribute("href", "/directory");
});
