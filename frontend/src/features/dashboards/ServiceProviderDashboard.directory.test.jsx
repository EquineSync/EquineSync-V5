// FF-27-R001/R003/R011 wiring: the provider's directory listing card sits on the provider dashboard right after the
// "Recurring and branded invoices" pointer, and only once GET /service-provider/directory/listing answers.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
jest.mock("../../hooks/useWorkspaceEditor", () => () => ({ busy: false, error: null, disabled: false, sourceError: null, execute: jest.fn() }));

const LISTING = "/service-provider/directory/listing";
const center = { ...routes.successor_center, handovers_enabled: false, provider: { id: "p1", name: "Dr Avery", role: "veterinarian" },
  counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [] };
let listing;
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => {
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: center });
    if (url === LISTING) return listing();
    return Promise.resolve({ data: { items: [] } });
  });
});
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test("while the directory is switched off the dashboard shows no listing card", async () => {
  listing = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  await screen.findByTestId("provider-recurring-invoices-pointer");
  await settle();
  expect(api.get).toHaveBeenCalledWith(LISTING, expect.anything());
  expect(screen.queryByTestId("provider-directory-listing")).toBeNull();
});

test("once the listing route answers, the card shows right after the invoices pointer", async () => {
  listing = () => Promise.resolve({ data: { listing: null, versions: [] } });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  const card = await screen.findByTestId("provider-directory-listing");
  expect(screen.getByTestId("provider-recurring-invoices-pointer").nextElementSibling).toBe(card);
  expect(card).toHaveTextContent("You have no listing.");
});
