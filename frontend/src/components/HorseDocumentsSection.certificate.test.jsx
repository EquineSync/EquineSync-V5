// The typed vet name arrives after recovery has opened, so it never races a restored draft.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "horse_owner" } }) }));
let mockRecovery;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => mockRecovery }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], draftId: "d", busy: false, sync: jest.fn(), add: jest.fn(), remove: jest.fn(), status: "ready" }) }));
import { toast } from "sonner";
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const recovery = (over) => ({ ready: true, restored: false, status: "ready", preserve: jest.fn().mockResolvedValue({}), complete: jest.fn(), discard: jest.fn(), guardLeave: jest.fn(), update: jest.fn(), ...over });
const listing = { data: { items: [], kinds: ["coggins_eia", "cvi", "vaccination_certificate"], kind_labels: {}, viewer: "owner", can_upload: true, can_archive: true } };
const answered = { data: { job: { certificate_answer: { veterinarian_name: "Dr. Pell" }, draft_result: { care_evidence: { certificate: { type: "health_certificate" } } } } } };
const draftReads = () => api.get.mock.calls.filter(([url]) => url.startsWith("/ai/"));

beforeEach(() => {
  jest.clearAllMocks();
  mockRecovery = recovery();
  window.history.pushState({}, "", "/owner/horses/h1?from=health&certificate_job=job1#owner-horse-documents");
  api.get.mockImplementation((url) => Promise.resolve(url.startsWith("/ai/") ? answered : listing));
});
afterEach(() => window.history.pushState({}, "", "/"));

test("nothing is read or filled until recovery has opened", async () => {
  mockRecovery = recovery({ ready: false, status: "preparing" });
  const { rerender } = render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-form");
  expect(draftReads()).toHaveLength(0);
  mockRecovery = recovery();
  rerender(<HorseDocumentsSection horseId="h1" />);
  await waitFor(() => expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell"));
});

test("the link is used up, so a reload can't fill the form again, and the rest of the address stays", async () => {
  render(<HorseDocumentsSection horseId="h1" />);
  await waitFor(() => expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell"));
  expect(window.location.search).toBe("?from=health");
  expect(window.location.hash).toBe("#owner-horse-documents");
});

test("a restored draft keeps its kind", async () => {
  mockRecovery = recovery({ restored: true });
  render(<HorseDocumentsSection horseId="h1" />);
  await waitFor(() => expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell"));
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("coggins_eia");
});

test("a draft with no saved name says so and fills nothing", async () => {
  api.get.mockImplementation((url) => Promise.resolve(url.startsWith("/ai/") ? { data: { job: {} } } : listing));
  render(<HorseDocumentsSection horseId="h1" />);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Type it here")));
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("");
});
