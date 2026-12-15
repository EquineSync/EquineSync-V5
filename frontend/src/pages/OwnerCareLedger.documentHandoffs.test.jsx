// FF-26-R006, the owner's side: documents a provider handed to this owner show with the horse's documents, on the
// horse's care page (/owner/horses/:horseId), the page an owner has whatever their role, and in the health view
// (/my-horses/health/:horseId), which takes the horse_owner role only (App.js).
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: jest.fn() } }));
jest.mock("../components/OwnerHandoverPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
const summary = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [], visible_sections: { identity: { name: "Juniper" } }, recent_owner_requests: [], training_summary: {} };
const HORSE = { id: "Juniper", barn_id: "barn-a", name: "Juniper", status: "active", owner_id: "alex" };
const HANDOFFS = "/me/document-handoffs";
// One handoff as GET /me/document-handoffs lists it (core/provider_document_handoffs.recipient_view).
const HANDOFF = { id: "pdh1", horse_id: "Juniper", horse_name: "Juniper", purpose: "visit_results", purpose_note: null, provider_user_id: "p1", provider_name: "Dr Avery",
  created_at: "2026-12-08T10:00:00+00:00", documents: [{ id: "d1", kind: "vet_report", title: "Lameness exam", filename: "exam.pdf", mime_type: "application/pdf", byte_size: 10,
    uploaded_at: "2026-12-08T09:30:00+00:00" }] };
const OFF = () => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } }));
// The page's other reads are not under test: visit prep answers 404, as it does where its switch is off, and the rest
// get the horse or the care summary.
const serve = (handoffs) => api.get.mockImplementation((url) => (url === HANDOFFS ? handoffs() : url === "/horses/Juniper/visit-prep" ? OFF()
  : Promise.resolve({ data: url === "/horses/Juniper" ? HORSE : summary })));
const show = (address) => render(
  <MemoryRouter initialEntries={[address]}><Routes>
    <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
    <Route path="/my-horses/health/:horseId" element={<OwnerCareLedger purpose="health" />} />
  </Routes></MemoryRouter>,
);
const reads = () => api.get.mock.calls.filter(([url]) => url === HANDOFFS);
const PAGES = [
  ["on the horse's care page", "/owner/horses/Juniper"],
  ["in the health view", "/my-horses/health/Juniper"],
];

beforeEach(() => { api.get.mockReset(); });

test.each(PAGES)("while handoffs are switched off (the route answers 404) nothing new shows %s, and the route is asked once", async (_, address) => {
  serve(OFF);
  show(address);
  await waitFor(() => expect(reads()).toHaveLength(1));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.queryByTestId("owner-document-handoffs")).toBeNull();
  expect(reads()).toHaveLength(1);
});

test.each(PAGES)("documents handed to the owner show with the horse's documents %s, for this horse only", async (_, address) => {
  serve(() => Promise.resolve({ data: { items: [HANDOFF, { ...HANDOFF, id: "pdh2", horse_id: "Other", horse_name: "Other",
    documents: [{ ...HANDOFF.documents[0], id: "d2", title: "Someone else's exam" }] }] } }));
  show(address);
  const card = await screen.findByTestId("owner-document-handoffs");
  expect(card).toHaveTextContent("Visit results");
  expect(card).toHaveTextContent("From Dr Avery");
  expect(card).toHaveTextContent("Lameness exam");
  expect(card).not.toHaveTextContent("Someone else's exam");
  expect(screen.getAllByTestId("owner-document-handoffs")).toHaveLength(1);
});
