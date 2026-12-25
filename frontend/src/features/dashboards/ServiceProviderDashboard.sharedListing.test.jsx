// FF-27 D5 (PROVIDER_FEATURES=directory_shares): a provider reads, in their message list, the directory listing a message
// shares, as GET /service-provider/messages reads it now (core/provider_messaging.list_provider_messages); and a Share
// link opens their dashboard with the listing in their message box, sent on the box's keyed send only while attached.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
const mockExecute = jest.fn();
const mockEditors = {};
jest.mock("../../hooks/useWorkspaceEditor", () => (options) => {
  mockEditors[options.adapter] = options;
  return { busy: false, error: null, disabled: false, sourceError: null, execute: mockExecute };
});

const center = { ...routes.successor_center, handovers_enabled: false, provider: { id: "p1", name: "Dr Avery", role: "veterinarian" },
  counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [], shared_horses: [{ id: "h1", name: "Halo" }],
  entitlements: { capabilities: { messaging: "granted" } } };
const LID = "pls_0123456789abcdef01234567";
const LISTING = { listing_id: LID, category: "farrier", display_name: "Steady Shoeing" };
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
    if (url === "/service-provider/messages/recipients") return Promise.resolve({ data: { horse: { id: "h1", name: "Halo" },
      recipients: [{ user_id: "trainer-1", name: "Sam Trainer", role: "trainer", relation: "trainer" }] } });
    return Promise.resolve({ data: { items: [] } });
  });
});
function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.search}</output>;
}
const atShare = (state = { sharedListing: LISTING }) => render(
  <MemoryRouter initialEntries={[{ pathname: "/dashboard/service-provider", search: `?share=${LID}`, state }]}>
    <ServiceProviderDashboard /><Where /></MemoryRouter>);
const write = async () => {
  fireEvent.change(await screen.findByTestId("provider-message-horse"), { target: { value: "h1" } });
  await screen.findByRole("option", { name: /Sam Trainer/ });
  fireEvent.change(screen.getByTestId("provider-message-to"), { target: { value: "trainer-1" } });
  fireEvent.change(screen.getByTestId("provider-message-subject"), { target: { value: "A farrier for Halo" } });
  fireEvent.change(screen.getByTestId("provider-message-body"), { target: { value: "This is who I would suggest." } });
};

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

test("a Share link puts the listing in the provider's box, and the keyed send carries its id", async () => {
  atShare();
  const draft = await screen.findByTestId("provider-message-shared-listing");
  expect(draft).toHaveTextContent("Steady Shoeing");
  await waitFor(() => expect(screen.getByTestId("provider-message-horse")).toHaveFocus());
  await write();
  fireEvent.click(screen.getByTestId("provider-message-send"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("send", { horse_id: "h1", to_user_id: "trainer-1",
    subject: "A farrier for Halo", body: "This is who I would suggest.", shared_listing_id: LID }));
  // The saved draft never holds it: the box's form is the four fields it always was.
  expect(Object.keys(mockEditors.provider_message_editor.form).sort()).toEqual(["body", "horse_id", "subject", "to_user_id"]);
  // Sent: the listing leaves the box and the address.
  await act(async () => { mockEditors.provider_message_editor.onSuccess(); });
  expect(screen.queryByTestId("provider-message-shared-listing")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/dashboard\/service-provider$/));
});

test("removed, the provider's send is exactly what it was before", async () => {
  atShare(null);
  const draft = await screen.findByTestId("provider-message-shared-listing");
  expect(draft).toHaveTextContent("A directory listing");
  fireEvent.click(within(draft).getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/dashboard\/service-provider$/));
  await write();
  fireEvent.click(screen.getByTestId("provider-message-send"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("send", { horse_id: "h1", to_user_id: "trainer-1",
    subject: "A farrier for Halo", body: "This is who I would suggest." }));
});
