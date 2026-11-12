// FF-31-R004: each provider document card shows what was stored: filename, type, size, and when it was received.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ServiceProviderDashboard from "./ServiceProviderDashboard";
import routes from "../../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../../lib/api";
import { toast } from "sonner";
import { DOCUMENT_REMOVAL_NOTICE } from "../../lib/documentRemoval";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../../components/ProviderSuccessionPanel", () => () => null);
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null, remove: async () => {} }) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1", role: "veterinarian", full_name: "Dr Avery" } }) }));

const doc = { id: "pdoc_1", title: "Lameness exam", filename: "exam.pdf", horse_name: "Juniper", kind: "vet_report", status: "uploaded",
              mime_type: "application/pdf", byte_size: 1572864, created_at: "2026-10-31", uploaded_at: "2026-11-01" };
const center = { ...routes.successor_center, handovers_enabled: false, entitlements: { capabilities: { document_uploads: "granted" } },
  provider: { id: "p1", name: "Dr Avery", role: "veterinarian" }, counts: {}, recent_vet_records: [], recent_farrier_records: [], visit_notes: [] };

let uuid = 0;
beforeAll(() => {   // jsdom has no crypto.randomUUID; the dashboard's editors name each request with one
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => `req-${++uuid}` } });
});

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/service-provider/operating-center" ? center
    : url === "/service-provider/documents" ? { items: [doc] } : { items: [] } }));
});

test("a card shows the stored filename, type and size, and says when the file was received", async () => {
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  expect(await screen.findByTestId("provider-document-stored-pdoc_1", {}, { timeout: 5000 })).toHaveTextContent("exam.pdf · PDF · 1.5 MB");
  expect(screen.getByTestId("provider-document-pdoc_1")).toHaveTextContent("received Nov 1, 2026");
});

test("a card whose upload never finished says when it was started, not received", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/service-provider/operating-center" ? center
    : url === "/service-provider/documents" ? { items: [{ ...doc, status: "upload_pending", uploaded_at: null }] } : { items: [] } }));
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  const card = await screen.findByTestId("provider-document-pdoc_1", {}, { timeout: 5000 });
  expect(card).toHaveTextContent("started Oct 31, 2026");
  expect(card).not.toHaveTextContent("received");
});
