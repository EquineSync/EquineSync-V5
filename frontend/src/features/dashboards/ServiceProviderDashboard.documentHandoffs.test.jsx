// FF-26-R006: the provider reaches "Hand documents to someone" on the dashboard, only where the plan grants document
// uploads, the capability making a handoff requires, and only where the server has the feature switched on. A provider
// who made handoffs and no longer has the capability still reaches them there, to withdraw them: their recipients keep
// reading them until then.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));

const HANDOFFS = "/service-provider/document-handoffs";
const center = (capabilities) => ({ ...routes.successor_center, handovers_enabled: false, entitlements: entitlements(capabilities),
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [],
  visit_notes: [], shared_horses: [{ id: "h1", name: "Juniper" }] });

let uuid = 0;
beforeAll(() => {   // jsdom has no crypto.randomUUID; the dashboard's editors name each request with one
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => `req-${++uuid}` } });
});
// The server sends one state for each of eight capabilities (core/provider_entitlements.py), and today's two plans send
// them alike: every one locked without the plan, every one granted with it (core/billing_provisioning.py).
const CAPABILITIES = ["client_notes", "advanced_reporting", "document_uploads", "messaging", "client_invites", "care_reminders",
  "recurring_invoices", "branded_invoices"];
const every = (state) => Object.fromEntries(CAPABILITIES.map((key) => [key, state]));
const WITHOUT_PLAN = every("locked");
const WITH_PLAN = every("granted");
// The whole entitlements answer (resolve_provider_entitlements): the plan in force, then each capability's state.
const entitlements = (capabilities) => (capabilities === WITHOUT_PLAN
  ? { plan_code: "service_provider_free", subscription_status: null, premium: false, source: "free_default", capabilities,
    verified_capabilities: [...CAPABILITIES].sort(), unverified_capabilities: [] }
  : { plan_code: "service_provider_premium", subscription_status: "active", premium: true, source: "subscriptions", capabilities,
    verified_capabilities: [...CAPABILITIES].sort(), unverified_capabilities: [] });
// The handoff card's reads answer in their own route's shape, and the roster answers 404, as it does where its switch
// is off. The dashboard's other cards are not under test here: their reads get an empty list object, whatever shape
// their own route sends.
const ROSTER = "/service-provider/roster";
const notFound = () => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } }));
const PURPOSES = ["visit_results", "certificate", "care_instructions", "follow_up", "other"];
const KINDS = ["vet_report", "farrier_report", "lab_result", "treatment_plan", "invoice_attachment", "other"];
const EMPTY = {
  [HANDOFFS]: { items: [], purposes: PURPOSES },
  "/service-provider/documents": { items: [], kinds: KINDS },
  "/service-provider/messages/recipients": { horse: { id: "h1", name: "Juniper", barn_id: "b1" }, recipients: [] },
};
const answer = (url, capabilities) => ({ data: url === "/service-provider/operating-center" ? center(capabilities) : EMPTY[url] || { items: [] } });
const serve = (capabilities, handoffs) => api.get.mockImplementation((url) => (url === ROSTER ? notFound()
  : url === HANDOFFS && handoffs ? handoffs() : Promise.resolve(answer(url, capabilities))));
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
const reads = (path) => api.get.mock.calls.filter(([url]) => url === path);
// Where a check says something is not on the page, it follows something that is: the stat row renders once the operating
// center has been read, in the render that mounts every card, and a card starts its reads in that render's effects.
const centerShown = () => screen.findByTestId("provider-stat-horses", {}, { timeout: 5000 });

beforeEach(() => { jest.clearAllMocks(); });

const MADE_EARLIER = { id: "pdh1", horse_id: "h1", horse_name: "Juniper", barn_id: "b1", purpose: "visit_results", purpose_note: null,
  document_ids: ["d1"], recipient_user_ids: ["o1"], status: "active", created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null,
  openable_documents: 1 };
const handoffRoutes = () => [...api.get.mock.calls, ...api.post.mock.calls].map(([url]) => String(url))
  .filter((url) => url.startsWith(HANDOFFS) || url === "/service-provider/messages/recipients");

test("without the plan (every capability locked) the provider's handoffs are read once and, with none, the card does not show", async () => {
  serve(WITHOUT_PLAN);
  show();
  await centerShown();
  await waitFor(() => expect(reads(HANDOFFS)).toHaveLength(1));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });   // the empty list is taken in
  expect(screen.queryByTestId("provider-document-handoffs")).toBeNull();
  // The one read of the list and nothing else: no people read, and nothing written.
  expect(handoffRoutes()).toEqual([HANDOFFS]);
});

test("without the plan, a provider who handed documents off earlier still sees them with Withdraw, and no form", async () => {
  serve(WITHOUT_PLAN, () => Promise.resolve({ data: { items: [MADE_EARLIER], purposes: PURPOSES } }));
  show();
  await centerShown();
  const card = await screen.findByTestId("provider-document-handoffs");
  expect(card).toHaveTextContent("You can't hand off more documents on this account right now. You can still withdraw the active ones below.");
  expect(within(card).getByTestId("provider-document-handoff-withdraw-pdh1")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-document-handoff-form")).toBeNull();
  expect(card).not.toHaveTextContent("Hand documents to someone");
  expect(handoffRoutes()).toEqual([HANDOFFS]);
});

test("with the plan's capabilities the card shows on the dashboard, offering the provider's shared horses", async () => {
  serve(WITH_PLAN);
  show();
  await centerShown();
  expect(reads(HANDOFFS)).toHaveLength(1);   // so "not asked" above is checked late enough
  expect(await screen.findByTestId("provider-document-handoffs")).toHaveTextContent("Hand documents to someone");
  expect(screen.getByTestId("provider-document-handoff-form")).toHaveTextContent("Juniper");
});

test("with the plan, where the server has handoffs switched off (the route answers 404), nothing shows and the route is asked once", async () => {
  serve(WITH_PLAN, notFound);
  show();
  await centerShown();
  await waitFor(() => expect(reads(HANDOFFS)).toHaveLength(1));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.queryByTestId("provider-document-handoffs")).toBeNull();
  expect(reads(HANDOFFS)).toHaveLength(1);
  expect(reads("/service-provider/messages/recipients")).toEqual([]);
  // The dashboard's editors open their drafts with a POST of their own; nothing is written to the handoff routes.
  expect(api.post.mock.calls.filter(([url]) => String(url).startsWith(HANDOFFS))).toEqual([]);
});

// No plan sends the answers in the next three tests today. The server states each capability on its own and the
// dashboard reads each on its own, so these say what a plan that separated them would show. They pin the card to its
// own capabilities; they are not evidence of a state a provider can reach.
test.each(["locked", "disabled_pending_verification"])(
  "not a plan today: with document uploads %s the form is not offered, and earlier handoffs still show with Withdraw", async (state) => {
    serve({ ...WITH_PLAN, document_uploads: state }, () => Promise.resolve({ data: { items: [MADE_EARLIER], purposes: PURPOSES } }));
    show();
    await centerShown();
    const card = await screen.findByTestId("provider-document-handoffs");
    expect(within(card).getByTestId("provider-document-handoff-withdraw-pdh1")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-document-handoff-form")).toBeNull();
    expect(handoffRoutes()).toEqual([HANDOFFS]);
  });

test("not a plan today: without client notes the card still shows", async () => {
  serve({ ...WITH_PLAN, client_notes: "locked" });
  show();
  expect(await screen.findByTestId("provider-document-handoffs", {}, { timeout: 5000 })).toHaveTextContent("Hand documents to someone");
});

// The card is told whether the plan includes provider messaging: a horse chosen in it reads its people only where it
// does (useProviderRecipients reads them per horse, in the handler that chooses the horse).
const chooseHorse = async () => {
  const form = await screen.findByTestId("provider-document-handoff-form", {}, { timeout: 5000 });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
};

test("not a plan today: without provider messaging the card does not read the people it could name, and says why", async () => {
  serve({ ...WITH_PLAN, messaging: "locked" });
  show();
  await chooseHorse();
  expect(await screen.findByTestId("provider-document-handoff-no-messaging")).toHaveTextContent("provider messaging, which your plan does not include now");
  expect(reads("/service-provider/messages/recipients")).toEqual([]);   // the read is started in the handler that chose the horse
});

test("with provider messaging the card reads the people it can name for the horse chosen", async () => {
  serve(WITH_PLAN);
  show();
  await chooseHorse();
  await waitFor(() => expect(reads("/service-provider/messages/recipients").length).toBeGreaterThanOrEqual(1));
  expect(reads("/service-provider/messages/recipients")[0][1]).toEqual(expect.objectContaining({ params: { horse_id: "h1" } }));
  expect(screen.queryByTestId("provider-document-handoff-no-messaging")).toBeNull();
});
