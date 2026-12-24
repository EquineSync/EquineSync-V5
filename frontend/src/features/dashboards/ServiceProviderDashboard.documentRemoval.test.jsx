// FF-31-R008: archiving a provider document asks first and says what archiving really does.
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

const doc = { id: "pdoc_1", title: "Lameness exam", filename: "exam.pdf", horse_name: "Juniper", kind: "vet_report", status: "uploaded", uploaded_at: "2026-11-01" };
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

test("Archive asks first with the same notice, and archives once on confirm", async () => {
  api.delete.mockResolvedValue({ data: {} });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("provider-document-archive-pdoc_1", {}, { timeout: 5000 }));
  const panel = screen.getByTestId("provider-document-archive-confirm");
  expect(api.delete).not.toHaveBeenCalled();
  expect(panel).toHaveTextContent("Archive “Lameness exam”?");
  for (const line of DOCUMENT_REMOVAL_NOTICE) expect(panel).toHaveTextContent(line);
  fireEvent.click(screen.getByTestId("provider-document-archive-confirm-confirm"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Archived. This document no longer appears in EquineSync."));
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(api.delete.mock.calls[0][0]).toBe("/service-provider/documents/pdoc_1");
});

test("Keep it archives nothing", async () => {
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("provider-document-archive-pdoc_1", {}, { timeout: 5000 }));
  fireEvent.click(screen.getByTestId("provider-document-archive-confirm-cancel"));
  expect(screen.queryByTestId("provider-document-archive-confirm")).toBeNull();
  expect(api.delete).not.toHaveBeenCalled();
});

test("a refused archive keeps the question open and never reports success", async () => {
  api.delete.mockRejectedValue({ response: { data: { detail: "Document not found" } } });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("provider-document-archive-pdoc_1", {}, { timeout: 5000 }));
  fireEvent.click(screen.getByTestId("provider-document-archive-confirm-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Document not found"));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByTestId("provider-document-archive-confirm")).toBeInTheDocument();
  expect(screen.getByTestId("provider-document-archive-confirm-confirm")).not.toBeDisabled();
});

// FF-26-R006: an archive refused after the plan lapsed says the card's own words, never the server's "Premium" sentence.
test("an archive refused on a lapsed plan says the documents card's own words", async () => {
  api.delete.mockRejectedValue({ response: { status: 403, data: { detail: { code: "premium_required", capability: "document_uploads",
    state: "locked", plan_code: "free", message: "This is a Service Provider Premium capability." } } } });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("provider-document-archive-pdoc_1", {}, { timeout: 5000 }));
  fireEvent.click(screen.getByTestId("provider-document-archive-confirm-confirm"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  expect(toast.error).toHaveBeenCalledWith("Provider document uploads are part of the Provider plan.");
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByTestId("provider-document-archive-confirm")).toBeInTheDocument();
});

test("after an archive focus moves to the documents list", async () => {
  api.delete.mockResolvedValue({ data: {} });
  render(<MemoryRouter><ServiceProviderDashboard /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("provider-document-archive-pdoc_1", {}, { timeout: 5000 }));
  fireEvent.click(screen.getByTestId("provider-document-archive-confirm-confirm"));
  await waitFor(() => expect(screen.queryByTestId("provider-document-archive-confirm")).toBeNull());
  expect(document.activeElement).toBe(screen.getByTestId("provider-document-card-list"));
});
