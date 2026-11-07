// FF-46-R009 part C: the dashboard offers Horse records only while the server says handovers are on.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));

const center = (over) => ({ provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, entitlements: { premium: false, capabilities: {} },
  counts: {}, shared_horses: [], vet_records: [], farrier_records: [], visit_notes: [], ...over });
const serve = (body) => api.get.mockImplementation((url) => (url === "/service-provider/operating-center" ? Promise.resolve({ data: body }) : Promise.resolve({ data: { items: [] } })));

beforeEach(() => { jest.clearAllMocks(); });

test("the link shows while handovers are on", async () => {
  serve(center({ handovers_enabled: true }));
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  expect(await screen.findByTestId("provider-horses-link")).toHaveAttribute("href", "/service-provider/horses");
});

test("the link stays away with the switch off", async () => {
  serve(center({ handovers_enabled: false }));
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  await screen.findByTestId("provider-invoices-link");   // the header has loaded
  expect(screen.queryByTestId("provider-horses-link")).toBeNull();
});
