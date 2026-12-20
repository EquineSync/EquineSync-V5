// FF-07-R009: Invoices is a feature home, so the dashboard records it as an origin. Its own "Home" link goes back, not
// forward: Home must not then offer Back to Invoices (as Recommendations' "Back to Home" does).
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import ProviderInvoices from "./ProviderInvoices";
import { PageHeader } from "../components/Primitives";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "veterinarian" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready",
  preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: jest.fn() }) }));

const Home = () => <><PageHeader title="Provider Home" /><Link to="/service-provider/invoices">Open Invoices</Link></>;

beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockImplementation((url) => {
    if (url === "/subscriptions/me") return Promise.resolve({ data: { checkout_open: true } });
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: { shared_horses: [], grants: [], entitlements: { capabilities: {} } } });
    if (url === "/service-provider/payee-options") return Promise.resolve({ data: { default: { kind: "individual" }, individual: { name: "Dr. Vet", status: "eligible" } } });
    return Promise.resolve({ data: [] });
  });
});

test("Home leaves Home with no Back to Invoices", async () => {
  render(
    <MemoryRouter initialEntries={["/dashboard/service-provider"]}>
      <NavigationOriginTracker identity="author:veterinarian" />
      <Routes>
        <Route path="/dashboard/service-provider" element={<Home />} />
        <Route path="/service-provider/invoices" element={<ProviderInvoices />} />
      </Routes>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText("Open Invoices"));
  fireEvent.click(await screen.findByRole("link", { name: "Home" }));
  expect(await screen.findByText("Provider Home")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});
