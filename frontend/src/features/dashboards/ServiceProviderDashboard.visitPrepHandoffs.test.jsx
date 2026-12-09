// FF-26-R004 and FF-26-R006: the provider reaches "Before the visit" and "Hand documents to someone" on the dashboard,
// only where the plan grants the capability each route requires.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));

const NEW_READS = ["/service-provider/visit-prep/templates", "/service-provider/visit-prep", "/service-provider/document-handoffs"];
const center = (capabilities) => ({ ...routes.successor_center, handovers_enabled: false, entitlements: { capabilities },
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [],
  visit_notes: [], shared_horses: [{ id: "h1", name: "Juniper" }] });

let uuid = 0;
beforeAll(() => {   // jsdom has no crypto.randomUUID; the dashboard's editors name each request with one
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => `req-${++uuid}` } });
});
const serve = (capabilities) => api.get.mockImplementation((url) => Promise.resolve({
  data: url === "/service-provider/operating-center" ? center(capabilities) : { items: [] } }));
const show = () => render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); });

test("without client notes or document uploads neither card shows and neither route is asked", async () => {
  serve({ client_notes: "locked", document_uploads: "locked", messaging: "granted" });
  show();
  await screen.findByTestId("provider-stat-horses", {}, { timeout: 5000 });   // the operating center has been read
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/service-provider/operating-center")).toBe(true));
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(api.get.mock.calls.map(([url]) => url).filter((url) => NEW_READS.includes(url))).toEqual([]);
  expect(screen.queryByTestId("provider-visit-prep")).toBeNull();
  expect(screen.queryByTestId("provider-document-handoffs")).toBeNull();
});

test("with the plan's capabilities both cards show on the dashboard", async () => {
  serve({ client_notes: "granted", document_uploads: "granted", messaging: "granted" });
  show();
  expect(await screen.findByTestId("provider-visit-prep", {}, { timeout: 5000 })).toHaveTextContent("Before the visit");
  expect(await screen.findByTestId("provider-document-handoffs")).toHaveTextContent("Hand documents to someone");
  expect(screen.getByTestId("provider-document-handoff-form")).toHaveTextContent("Juniper");
});
