// FF-07-R009: Recommendations has a feature home, so a page opened from it keeps it as its origin. Its own "Back to
// Home" link goes back, not forward: Home must not then offer Back to Recommendations.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import ProviderRecommendations from "./ProviderRecommendations";
import { PageHeader } from "../components/Primitives";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const Home = () => <><PageHeader title="Provider Home" /><Link to="/service-provider/recommendations">Open Recommendations</Link></>;

beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/service-provider/operating-center"
    ? { shared_horses: [], recommendations_enabled: true } : { items: [], kinds: [] } }));
});

test("Back to Home leaves Home with no Back to Recommendations", async () => {
  render(
    <MemoryRouter initialEntries={["/dashboard/service-provider"]}>
      <NavigationOriginTracker identity="p1:veterinarian" />
      <Routes>
        <Route path="/dashboard/service-provider" element={<Home />} />
        <Route path="/service-provider/recommendations" element={<ProviderRecommendations />} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText("Open Recommendations"));
  fireEvent.click(await screen.findByTestId("recommendations-back"));
  expect(await screen.findByText("Provider Home")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});
