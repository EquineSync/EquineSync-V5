// FF-46-R009 part C: the dashboard offers handovers only while the server says they're on.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => {
  const { createElement } = require("react");
  return () => createElement("div", { "data-testid": "provider-succession-mounted" });
});
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));

const center = (handovers_enabled) => ({ ...routes.successor_center, handovers_enabled, entitlements: routes.center.entitlements,
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [] });
const serve = (body) => api.get.mockImplementation((url) => (url === "/service-provider/operating-center" ? Promise.resolve({ data: body }) : Promise.resolve({ data: { items: [] } })));
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); });

test("the link and the panel show while handovers are on", async () => {
  serve(center(true));
  show();
  expect(await screen.findByTestId("provider-horses-link")).toHaveAttribute("href", "/service-provider/horses");
  expect(screen.getByTestId("provider-succession-mounted")).toBeInTheDocument();
});

test("neither shows with the switch off, once the center has answered", async () => {
  serve(center(false));
  show();
  await screen.findByText("Active Grants");   // shown only from the center's answer
  expect(screen.queryByTestId("provider-horses-link")).toBeNull();
  expect(screen.queryByTestId("provider-succession-mounted")).toBeNull();
});
