// #1618: each card the Provider plan unlocks links to Membership, where a provider on their own account chooses the plan.
// A capability not yet available is opened by no plan, so its card gets no link; a capability already granted shows no
// locked card at all.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../components/ConnectStatusPanel", () => () => null);
jest.mock("../../components/HorseDocumentsSection", () => () => null);
jest.mock("./ProviderCredentialsCard", () => () => null);
jest.mock("../../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));
jest.mock("../../hooks/useWorkspaceEditor", () => () => ({ busy: false, error: null, disabled: false, sourceError: null, execute: jest.fn() }));
jest.setTimeout(20000);

// Each card, the capability that opens it, and the test ids of its locked card and its link.
const CARDS = [
  { card: "notes", capability: "client_notes" },
  { card: "reports", capability: "advanced_reporting" },
  { card: "clients", capability: "client_invites" },
  { card: "care-reminders", capability: "care_reminders" },
  { card: "messages", capability: "messaging" },
  { card: "documents", capability: "document_uploads" },
];
const ALL = (state) => Object.fromEntries(CARDS.map(({ capability }) => [capability, state]));
const centerWith = (capabilities) => ({ ...routes.successor_center, handovers_enabled: false, entitlements: { capabilities },
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [],
  shared_horses: [{ id: "h1", name: "Juniper" }] });
const serveCenter = (capabilities) => api.get.mockImplementation((url) => Promise.resolve({
  data: url === "/service-provider/operating-center" ? centerWith(capabilities) : { items: [] } }));
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);

beforeEach(() => jest.clearAllMocks());

describe.each(CARDS)("the $card card", ({ card, capability }) => {
  test("off the plan, the locked card links to Membership", async () => {
    serveCenter(ALL("locked"));
    show();
    const locked = await screen.findByTestId(`provider-${card}-locked`);
    const link = within(locked).getByTestId(`provider-${card}-plan-link`);
    expect(link).toHaveAttribute("href", "/billing/subscription");
    expect(link.textContent).toBe("Choose the Provider plan on Membership");
    expect(locked).toHaveTextContent("Membership");
    expect(locked).not.toHaveTextContent("Billing");
  });

  test("a capability not yet available keeps its locked card and gets no link", async () => {
    serveCenter({ ...ALL("locked"), [capability]: "disabled_pending_verification" });
    show();
    await screen.findByTestId(`provider-${card}-locked`);
    expect(screen.queryByTestId(`provider-${card}-plan-link`)).toBeNull();
  });

  test("on the plan there is no locked card and no link", async () => {
    serveCenter({ ...ALL("locked"), [capability]: "granted" });
    show();
    await screen.findByTestId(`provider-${CARDS.find((c) => c.card !== card).card}-locked`);
    expect(screen.queryByTestId(`provider-${card}-locked`)).toBeNull();
    expect(screen.queryByTestId(`provider-${card}-plan-link`)).toBeNull();
  });
});
