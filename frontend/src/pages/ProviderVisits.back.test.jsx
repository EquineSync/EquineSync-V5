// FF-07-R009: Visits is a feature home, so the dashboard records it as an origin. Its own "Home" link goes back, not
// forward: Home must not then offer Back to Visits.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import ProviderVisits from "./ProviderVisits";
import routes from "./__fixtures__/provider_visit_routes.json";
import { PageHeader } from "../components/Primitives";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false, user: { role: "veterinarian" } };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const Home = () => <><PageHeader title="Provider Home" /><Link to="/service-provider/visits">Open Visits</Link></>;

beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockImplementation((url) => Promise.resolve({ data: { "/service-provider/visits": routes.visits,
    "/service-provider/visit-requests": routes.requests, "/service-provider/operating-center": routes.center,
    "/subscriptions/me": { checkout_open: true } }[url] }));
});

test("Home leaves Home with no Back to Visits", async () => {
  render(
    <MemoryRouter initialEntries={["/dashboard/service-provider"]}>
      <NavigationOriginTracker identity="p1:veterinarian" />
      <Routes>
        <Route path="/dashboard/service-provider" element={<Home />} />
        <Route path="/service-provider/visits" element={<ProviderVisits />} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText("Open Visits"));
  await screen.findByTestId("provider-visit-requests");   // loaded: the Home link is not remounted after the click
  fireEvent.click(screen.getByTestId("provider-visits-back"));
  expect(await screen.findByText("Provider Home")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});
