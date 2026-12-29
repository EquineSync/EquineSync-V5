// #1618: each card the Provider plan unlocks links to My Membership, where a provider on their own account chooses the plan.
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
let mockNative = false;
let mockStore = true;
jest.mock("../../native/storeBilling", () => ({ ...jest.requireActual("../../native/storeBilling"), storeBillingAvailable: () => mockStore }));
jest.mock("../../lib/nativeShell", () => ({ ...jest.requireActual("../../lib/nativeShell"), isNativeShell: () => mockNative }));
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
// GET /subscriptions/me says whether the web Checkout would open; the links show only when it says so.
const OPEN = () => Promise.resolve({ data: { checkout_open: true } });
const serveCenter = (capabilities, me = OPEN) => api.get.mockImplementation((url) => (url === "/subscriptions/me" ? me()
  : Promise.resolve({ data: url === "/service-provider/operating-center" ? centerWith(capabilities) : { items: [] } })));
const meReads = () => api.get.mock.calls.filter(([url]) => url === "/subscriptions/me").length;
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); mockNative = false; mockStore = true; });

describe.each(CARDS)("the $card card", ({ card, capability }) => {
  test("off the plan, the locked card links to My Membership", async () => {
    serveCenter(ALL("locked"));
    show();
    const locked = await screen.findByTestId(`provider-${card}-locked`);
    const link = await within(locked).findByTestId(`provider-${card}-plan-link`);
    expect(link).toHaveAttribute("href", "/billing/subscription");
    expect(link.textContent).toBe("Choose the Provider plan on My Membership");
    expect(within(locked).getByTestId(`provider-${card}-plan-link-lead`).textContent).toMatch(/^ Upgrade on My Membership to \S/);
    expect(locked).not.toHaveTextContent("Billing");
  });

  test("a capability not yet available keeps its locked card and gets no link", async () => {
    serveCenter({ ...ALL("locked"), [capability]: "disabled_pending_verification" });
    show();
    await screen.findByTestId(`provider-${card}-locked`);
    await screen.findByTestId(`provider-${CARDS.find((c) => c.card !== card).card}-plan-link`);   // the read has answered
    expect(screen.queryByTestId(`provider-${card}-plan-link`)).toBeNull();
    expect(screen.getByTestId(`provider-${card}-locked`)).not.toHaveTextContent("Upgrade");   // no plan opens it
  });

  test("on the plan there is no locked card and no link", async () => {
    serveCenter({ ...ALL("locked"), [capability]: "granted" });
    show();
    await screen.findByTestId(`provider-${CARDS.find((c) => c.card !== card).card}-locked`);
    expect(screen.queryByTestId(`provider-${card}-locked`)).toBeNull();
    expect(screen.queryByTestId(`provider-${card}-plan-link`)).toBeNull();
  });
});

describe("while the web Checkout would refuse, the locked cards keep their words and offer no link", () => {
  test.each([
    ["closed", () => Promise.resolve({ data: { checkout_open: false } })],
    ["not said", () => Promise.resolve({ data: { subscription: null } })],
    ["unread (a server error)", () => Promise.reject({ response: { status: 500 } })],
    ["unread (no answer)", () => Promise.reject(new Error("Network Error"))],
  ])("%s", async (_name, me) => {
    serveCenter(ALL("locked"), me);
    show();
    const locked = await screen.findByTestId("provider-notes-locked");
    await settle();
    expect(locked).toHaveTextContent("Visit notes and client notes are part of the Provider plan.");
    expect(document.body).not.toHaveTextContent("Upgrade on My Membership");   // nothing to choose there: no instruction
    CARDS.forEach(({ card }) => {   // each locked card still says the feature needs the plan, without the link
      expect(screen.getByTestId(`provider-${card}-locked`)).toHaveTextContent(/part of the Provider plan\./);
      expect(screen.queryByTestId(`provider-${card}-plan-link`)).toBeNull();
    });
    expect(document.body).not.toHaveTextContent(/coming soon|available soon/i);
    expect(document.body).not.toHaveTextContent(/Premium/);   // FF-26-R006: one paid plan, called the Provider plan
  });
});

// FF-26-R006: the dashboard names today's one paid plan. The API field is still entitlements.premium; the words never are.
test("on the plan each card says it is included in the Provider plan, and the page never says Premium", async () => {
  const capabilities = ALL("granted");
  api.get.mockImplementation((url) => (url === "/subscriptions/me" ? OPEN() : Promise.resolve({
    data: url === "/service-provider/operating-center"
      ? { ...centerWith(capabilities), entitlements: { premium: true, capabilities } } : { items: [] } })));
  show();
  // Each card's status label (StatusPill takes no test id, so it is found by its words inside the card).
  for (const card of ["reports", "clients", "care-reminders", "messages", "documents"]) {
    expect(within(await screen.findByTestId(`provider-${card}`)).getByText("Included in the Provider plan")).toBeVisible();
  }
  expect(within(screen.getByTestId("provider-plan-row")).getByText("Provider plan")).toBeVisible();
  await settle();
  expect(document.body).not.toHaveTextContent(/Premium/);
});

test("every link on the page shares one read of whether Checkout would open", async () => {
  serveCenter(ALL("locked"));
  show();
  await screen.findByTestId("provider-documents-plan-link");
  await settle();
  expect(meReads()).toBe(1);
});

test("a provider whose cards are all open is never asked about Checkout", async () => {
  serveCenter(ALL("granted"));
  show();
  await screen.findByTestId("dashboard-service-provider");
  await settle();
  expect(meReads()).toBe(0);
});

test("inside the app the links show without that read: the store's sheet is not governed by it", async () => {
  mockNative = true;
  serveCenter(ALL("locked"), () => Promise.resolve({ data: { checkout_open: false } }));
  show();
  expect(await screen.findByTestId("provider-notes-plan-link")).toHaveAttribute("href", "/billing/subscription");
  expect(meReads()).toBe(0);
});
