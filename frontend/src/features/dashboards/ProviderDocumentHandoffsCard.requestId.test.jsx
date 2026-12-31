// FF-26-R006: a handoff carries one request id per form contents. The same choices sent again (after an answer was
// lost, say) carry the same id, so the server answers from the handoff it stored and tells nobody twice
// (core/provider_document_handoffs.create); a change, or a saved handoff, starts a new one.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const HANDOFFS = "/service-provider/document-handoffs";
const DOCUMENTS = "/service-provider/documents";
const PEOPLE = "/service-provider/messages/recipients";
const HORSES = [{ id: "h1", name: "Comet" }];
const doc = (id, over = {}) => ({ id, horse_id: "h1", horse_name: "Comet", barn_id: "b1", provider_user_id: "p1", kind: "vet_report",
  title: `Report ${id}`, filename: `${id}.pdf`, mime_type: "application/pdf", byte_size: 4821, status: "uploaded", sha256: "9f2c".repeat(16),
  created_at: "2026-12-08T09:00:00+00:00", uploaded_at: "2026-12-08T09:01:00+00:00", archived_at: null, ...over });
const saved = { id: "pdh9", horse_id: "h1", horse_name: "Comet", barn_id: "b1", purpose: "certificate", purpose_note: null,
  document_ids: ["d1"], recipient_user_ids: ["o1"], status: "active", created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null, openable_documents: 1 };

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => {
    if (url === HANDOFFS) return Promise.resolve({ data: { items: [], purposes: ["visit_results", "certificate", "care_instructions", "follow_up", "other"] } });
    if (url === DOCUMENTS) return Promise.resolve({ data: { items: [doc("d1"), doc("d4")], kinds: ["vet_report"] } });
    if (url === PEOPLE) return Promise.resolve({ data: { horse: { id: "h1", name: "Comet", barn_id: "b1" },
      recipients: [{ user_id: "o1", name: "Olive Owner", role: "horse_owner", relation: "owner" }] } });
    return Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } }));
  });
});

const sentIds = () => api.post.mock.calls.filter(([url]) => url === HANDOFFS).map(([, body]) => body.request_id);

test("R006 the same choices sent again carry the same request id; a change or a saved handoff starts a new one", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: saved })
    .mockResolvedValueOnce({ data: { ...saved, id: "pdh10" } });
  render(<ProviderDocumentHandoffsCard granted messagingGranted horses={HORSES} />);
  const form = await screen.findByTestId("provider-document-handoff-form");
  const submit = within(form).getByTestId("provider-document-handoff-submit");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Report d1" }));
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Olive Owner (owner)" }));
  fireEvent.change(within(form).getByLabelText("What they are for"), { target: { value: "certificate" } });
  fireEvent.click(submit);                                           // no answer comes back
  await within(form).findByTestId("provider-document-handoff-error");
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);                                           // sent again, unchanged: the same id
  await screen.findByTestId("provider-document-handoff-pdh9");
  const [first, again] = sentIds();
  expect(typeof first).toBe("string");
  expect(first).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(again).toBe(first);
  // Saved, so the form starts afresh, and the next handoff carries a new id.
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Report d1" }));
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Olive Owner (owner)" }));
  fireEvent.change(within(form).getByLabelText("What they are for"), { target: { value: "certificate" } });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await screen.findByTestId("provider-document-handoff-pdh10");
  expect(sentIds()[2]).not.toBe(first);
});

test("R006 changing the choices after a lost answer sends a new request id", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: { ...saved, document_ids: ["d1", "d4"] } });
  render(<ProviderDocumentHandoffsCard granted messagingGranted horses={HORSES} />);
  const form = await screen.findByTestId("provider-document-handoff-form");
  const submit = within(form).getByTestId("provider-document-handoff-submit");
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Report d1" }));
  fireEvent.click(await within(form).findByRole("checkbox", { name: "Olive Owner (owner)" }));
  fireEvent.change(within(form).getByLabelText("What they are for"), { target: { value: "certificate" } });
  fireEvent.click(submit);
  await within(form).findByTestId("provider-document-handoff-error");
  fireEvent.click(within(form).getByRole("checkbox", { name: "Report d4" }));   // another document: a different handoff
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await screen.findByTestId("provider-document-handoff-pdh9");
  const [first, changed] = sentIds();
  expect(changed).not.toBe(first);
});
