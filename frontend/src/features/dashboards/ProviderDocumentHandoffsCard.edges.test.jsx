// FF-26-R006, the provider's side: a withdrawal with no answer reads the handoffs again (routes/provider_documents.py).
// If that read is refused (the session ended: 401; the plan no longer covers it: the coded 403 of
// core/provider_entitlements.py; the switch went off: 404), the card is taken away, as a refused first read leaves it
// away; it does not keep showing the old list.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const HANDOFFS = "/service-provider/document-handoffs";
const HORSES = [{ id: "h1", name: "Comet" }];
const handoff = { id: "pdh1", horse_id: "h1", horse_name: "Comet", barn_id: "b1", purpose: "visit_results",
  purpose_note: null, document_ids: ["d1", "d2"], recipient_user_ids: ["o1"], status: "active",
  created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null };
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
const PURPOSES = ["visit_results", "certificate", "care_instructions", "follow_up", "other"];
const PLAN_REFUSAL = { code: "premium_required", capability: "document_uploads", state: "locked", plan_code: "service_provider_free",
  message: "This is a Service Provider Premium capability." };
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const reads = () => api.get.mock.calls.filter(([url]) => url === HANDOFFS).length;

beforeEach(() => { jest.clearAllMocks(); });

test.each([
  ["the session ended (401)", refused(401, "Session ended")],
  ["the plan no longer covers it (403)", refused(403, PLAN_REFUSAL)],
  ["the switch is off (404)", refused(404, "Not found")],
])("a withdrawal with no answer reads the handoffs again; when %s, the card is taken away", async (_, refusal) => {
  const answers = [() => Promise.resolve({ data: { items: [handoff], purposes: PURPOSES } }), () => Promise.reject(refusal)];
  api.get.mockImplementation((url) => (url === HANDOFFS ? answers.shift()() : Promise.reject(refused(404, "Not found"))));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  render(<ProviderDocumentHandoffsCard granted horses={HORSES} />);
  fireEvent.click(await screen.findByTestId("provider-document-handoff-withdraw-pdh1"));
  fireEvent.click(screen.getByTestId("provider-document-handoff-withdraw-yes-pdh1"));
  await waitFor(() => expect(reads()).toBe(2));
  await settle();
  expect(screen.queryByTestId("provider-document-handoffs")).toBeNull();
  expect(screen.queryByTestId("provider-document-handoff-withdraw-pdh1")).toBeNull();
});
