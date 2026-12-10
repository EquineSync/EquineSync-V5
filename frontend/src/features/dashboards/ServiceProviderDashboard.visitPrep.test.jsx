// FF-26-R001 and FF-26-R004: the provider reaches the roster by location and "Before the visit" on the dashboard, the
// second only where the plan grants the capability its routes require.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));

const NEW_READS = ["/service-provider/visit-prep/templates", "/service-provider/visit-prep"];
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
// The visit prep card's reads answer in their own route's shape, and the roster answers 404, as it does where its switch
// is off. The dashboard's other cards are not under test here: their reads get an empty list object, whatever shape
// their own route sends.
const ROSTER = "/service-provider/roster";
const notFound = () => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } }));
const KINDS = ["task", "readiness", "reminder"];
const EMPTY = { "/service-provider/visit-prep/templates": { items: [], kinds: KINDS } };
const answer = (url, capabilities, over = {}) => ({
  data: url === "/service-provider/operating-center" ? center(capabilities) : over[url] || EMPTY[url] || { items: [] } });
const serve = (capabilities) => api.get.mockImplementation((url) => (url === ROSTER ? notFound() : Promise.resolve(answer(url, capabilities))));
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
const asked = () => api.get.mock.calls.map(([url]) => url);
// Where a check says something is not on the page, it follows something that is: the stat row renders once the operating
// center has been read, in the render that mounts every card, and a card starts its reads in that render's effects. The
// visit prep card shows nothing until its reads answer, so one that has asked for nothing by then shows nothing.
const centerShown = () => screen.findByTestId("provider-stat-horses", {}, { timeout: 5000 });

beforeEach(() => { jest.clearAllMocks(); });

test("without the plan (every capability locked) the card does not show and its routes are not asked", async () => {
  serve(WITHOUT_PLAN);
  show();
  await centerShown();
  expect(asked().filter((url) => NEW_READS.includes(url))).toEqual([]);
  expect(screen.queryByTestId("provider-visit-prep")).toBeNull();
});

test("with the plan's capabilities the card shows on the dashboard, and its routes were asked by the time the stat row showed", async () => {
  serve(WITH_PLAN);
  show();
  await centerShown();
  expect(asked().filter((url) => NEW_READS.includes(url)).sort()).toEqual([...NEW_READS].sort());   // so "not asked" above is checked late enough
  expect(await screen.findByTestId("provider-visit-prep")).toHaveTextContent("Before the visit");
});

// No plan sends the answers in the next three tests today. The server states each capability on its own and the
// dashboard reads each on its own, so these say what a plan that separated them would show. They pin the card to its
// own capabilities; they are not evidence of a state a provider can reach.
test("not a plan today: without document uploads, visit prep still shows", async () => {
  serve({ ...WITH_PLAN, document_uploads: "locked" });
  show();
  expect(await screen.findByTestId("provider-visit-prep", {}, { timeout: 5000 })).toHaveTextContent("Before the visit");
});

test("not a plan today: without client notes, visit prep does not show and its routes are not asked", async () => {
  serve({ ...WITH_PLAN, client_notes: "locked" });
  show();
  await centerShown();
  expect(asked().filter((url) => NEW_READS.includes(url))).toEqual([]);
  expect(screen.queryByTestId("provider-visit-prep")).toBeNull();
});

// The card is told whether the plan includes provider messaging: a horse chosen in it reads its people only where it
// does (useProviderRecipients reads them per horse, in the handler that chooses the horse).
const TEMPLATE = { id: "pvpt1", provider_user_id: "p1", name: "Farrier visit", archived: false, created_at: "2026-12-01T09:00:00+00:00", items: [{ key: "i1", label: "Bring him in", kind: "task" }] };
const serveWithTemplate = (capabilities) => api.get.mockImplementation((url) => (url === ROSTER ? notFound() : Promise.resolve(answer(url, capabilities, {
  "/service-provider/visit-prep/templates": { items: [TEMPLATE], kinds: KINDS },
  "/service-provider/messages/recipients": { horse: { id: "h1", name: "Juniper", barn_id: "b1" }, recipients: [] },
}))));
const chooseHorse = async () => {
  const apply = await screen.findByTestId("provider-visit-prep-apply-form", {}, { timeout: 5000 });
  fireEvent.change(within(apply).getByLabelText("Template"), { target: { value: "pvpt1" } });
  fireEvent.change(within(apply).getByLabelText("Horse"), { target: { value: "h1" } });
};
const recipientReads = () => api.get.mock.calls.filter(([url]) => url === "/service-provider/messages/recipients");

test("not a plan today: without provider messaging the card does not read the people it could name, and says why", async () => {
  serveWithTemplate({ ...WITH_PLAN, messaging: "locked" });
  show();
  await chooseHorse();
  expect(await screen.findByTestId("provider-visit-prep-no-messaging")).toHaveTextContent("provider messaging, which your plan does not include now");
  expect(recipientReads()).toEqual([]);   // the read is started in the handler that chose the horse, before this sentence shows
});

test("with provider messaging the card reads the people it can name for the horse chosen", async () => {
  serveWithTemplate(WITH_PLAN);
  show();
  await chooseHorse();
  await waitFor(() => expect(recipientReads().length).toBeGreaterThanOrEqual(1));
  expect(recipientReads()[0][1]).toEqual(expect.objectContaining({ params: { horse_id: "h1" } }));
  expect(screen.queryByTestId("provider-visit-prep-no-messaging")).toBeNull();
});

// FF-26-R001: the roster sits on the dashboard every provider lands on, whatever else is switched on.
test("the roster by location shows on the dashboard where the server has it, and nothing where it does not", async () => {
  const roster = { complete: true, horse_count: 1, location_count: 1,
    locations: [{ barn_id: "b1", barn_name: "Hillside Barn", horse_count: 1, horses: [{ id: "h1", barn_id: "b1", name: "Juniper", breed: "Hanoverian", age: 9, sex: "mare", status: "active", discipline: "dressage", allergies: [],
      services: [{ category: "vet", source: "assignment", last_service_date: null, next_due_date: null }] }] }] };
  api.get.mockImplementation((url) => (url === ROSTER ? Promise.resolve({ data: roster })
    : Promise.resolve(answer(url, WITHOUT_PLAN))));
  const { unmount } = show();
  expect(await screen.findByTestId("provider-roster", {}, { timeout: 5000 })).toHaveTextContent("Hillside Barn · 1 horse");
  unmount();
  // The roster answers 404. The visit prep card is mounted in the same render and shows after its own two reads, so
  // once it is on the page the roster's answer has been handled too.
  api.get.mockImplementation((url) => (url === ROSTER ? notFound() : Promise.resolve(answer(url, WITH_PLAN))));
  show();
  await screen.findByTestId("provider-visit-prep", {}, { timeout: 5000 });
  expect(asked().filter((url) => url === ROSTER)).toHaveLength(2);
  expect(screen.queryByTestId("provider-roster")).toBeNull();
});
