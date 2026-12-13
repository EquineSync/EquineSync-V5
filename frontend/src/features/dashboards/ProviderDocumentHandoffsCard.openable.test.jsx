// FF-26-R006: the provider's row says when some of a handoff's documents can no longer be opened. The server counts,
// for an active handoff, the documents its recipients are still sent (core/provider_document_handoffs.py: uploaded,
// not archived, their file still stored). The count says nothing about whether each recipient is still connected to
// the horse, so the row states only what is true whoever reads: how many can no longer be opened.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const HANDOFFS = "/service-provider/document-handoffs";
const PURPOSES = ["visit_results", "certificate", "care_instructions", "follow_up", "other"];
const handoff = (over = {}) => ({ id: "pdh1", horse_id: "h1", horse_name: "Comet", barn_id: "b1", purpose: "visit_results",
  purpose_note: null, document_ids: ["d1", "d4"], recipient_user_ids: ["o1"], status: "active",
  created_at: "2026-12-08T10:00:00+00:00", withdrawn_at: null, ...over });
const serve = (items) => api.get.mockImplementation((url) => (url === HANDOFFS
  ? Promise.resolve({ data: { items, purposes: PURPOSES } })
  : Promise.reject(Object.assign(new Error("status 404"), { response: { status: 404, data: { detail: "Not found" } } }))));
const show = (granted = true) => render(<ProviderDocumentHandoffsCard granted={granted} messagingGranted={granted} horses={[{ id: "h1", name: "Comet" }]} />);
const row = () => screen.findByTestId("provider-document-handoff-pdh1");

beforeEach(() => { jest.clearAllMocks(); });

test.each([
  ["every document still sent", { openable_documents: 2 }, "2 documents · to 1 person"],
  ["one of two archived", { openable_documents: 1 }, "2 documents (1 can no longer be opened) · to 1 person"],
  ["two of three archived", { document_ids: ["d1", "d4", "d5"], openable_documents: 1 }, "3 documents (2 can no longer be opened) · to 1 person"],
  ["every one of several archived", { openable_documents: 0 }, "2 documents (none can be opened now) · to 1 person"],
  ["its only document archived", { document_ids: ["d1"], openable_documents: 0 }, "1 document (it can no longer be opened) · to 1 person"],
  ["a withdrawn handoff, which carries no count", { status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00", openable_documents: null },
    "2 documents · to 1 person"],
  // The screen is deployed before the server: an answer from a server that does not send the count yet.
  ["an answer with no count", {}, "2 documents · to 1 person"],
])("%s", async (_, over, words) => {
  serve([handoff(over)]);
  show();
  expect(await row()).toHaveTextContent(words);
});

test("the same words show where the account can no longer make a handoff", async () => {
  serve([handoff({ openable_documents: 1 })]);
  show(false);
  expect(await row()).toHaveTextContent("2 documents (1 can no longer be opened) · to 1 person");
});

test("once a handoff is withdrawn its row no longer says what can be opened", async () => {
  serve([handoff({ openable_documents: 1 })]);
  api.post.mockResolvedValueOnce({ data: handoff({ status: "withdrawn", withdrawn_at: "2026-12-09T10:00:00+00:00", openable_documents: null }) });
  show();
  expect(await row()).toHaveTextContent("(1 can no longer be opened)");
  fireEvent.click(screen.getByTestId("provider-document-handoff-withdraw-pdh1"));
  fireEvent.click(screen.getByTestId("provider-document-handoff-withdraw-yes-pdh1"));
  await waitFor(() => expect(screen.getByTestId("provider-document-handoff-status-pdh1")).toHaveTextContent(/^Withdrawn /));
  expect(await row()).toHaveTextContent("2 documents · to 1 person");
  expect(await row()).not.toHaveTextContent("can no longer be opened");
});
