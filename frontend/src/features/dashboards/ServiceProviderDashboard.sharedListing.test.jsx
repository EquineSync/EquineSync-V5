// FF-27 D5 (PROVIDER_FEATURES=directory_shares): a provider reads, in their message list, the directory listing a message
// shares, as GET /service-provider/messages reads it now (core/provider_messaging.list_provider_messages).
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

const center = { ...routes.successor_center, handovers_enabled: false, provider: { id: "p1", name: "Dr Avery", role: "veterinarian" },
  counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [],
  entitlements: { capabilities: { messaging: "granted" } } };
const message = (id, over) => ({ id, subject: "A farrier for Halo", body: "The barn uses this farrier.", from_name: "Sam Trainer",
  created_at: "2026-12-24T10:00:00Z", ...over });
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => {
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: center });
    if (url === "/service-provider/messages") return Promise.resolve({ data: { items: [
      message("m1", { shared_listing: { state: "shown", listing_id: "pls_0123456789abcdef01234567", category: "farrier", display_name: "Steady Shoeing" } }),
      message("m2", { shared_listing: { state: "hidden", message: "This listing is no longer in the directory." } }),
      message("m3", {}),
    ] } });
    return Promise.resolve({ data: { items: [] } });
  });
});

test("each message shows the listing it shares as it reads now, and one that shares nothing is unchanged", async () => {
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  const shown = await screen.findByTestId("provider-message-shared-listing-m1");
  expect(shown).toHaveTextContent("Shared Listing");
  expect(shown).toHaveTextContent("Steady Shoeing");
  expect(shown).toHaveTextContent("Farrier");
  expect(screen.getByTestId("provider-message-shared-listing-m2")).toHaveTextContent(/^This listing is no longer in the directory\.$/);
  expect(screen.queryByTestId("provider-message-shared-listing-m3")).toBeNull();
  expect(screen.getByTestId("provider-message-m3")).toHaveTextContent("The barn uses this farrier.");
});
