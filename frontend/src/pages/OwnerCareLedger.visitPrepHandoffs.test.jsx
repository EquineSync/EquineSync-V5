// FF-26-R004 and FF-26-R006, the owner's side: a provider's visit prep shows on the horse's care page, and documents a
// provider handed to this owner show with the horse's documents, on the care page and in the health view. The care
// page (/owner/horses/:horseId) is the one a parent or a rider who owns the horse has; the health view takes the
// horse_owner role only (App.js).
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
const PREP = "/horses/Juniper/visit-prep";
const HORSE = { id: "Juniper", barn_id: "barn-a", name: "Juniper", status: "active", owner_id: "alex" };   // read by the panel to decide who may answer
const HANDOFFS = "/me/document-handoffs";
const LIST = { id: "pvpl1", template_name: "Farrier visit", horse_id: "Juniper", horse_name: "Juniper", barn_id: "barn-a", day: "2026-12-14", status: "open",
  created_at: "2026-12-10T09:00:00+00:00", label: "Visit prep", professional: { user_id: "p1", name: "Dr Avery" },
  tasks: [], readiness: [{ key: "i1", label: "Any lameness?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }], reminders: [] };
const HANDOFF = { id: "pdh1", horse_id: "Juniper", horse_name: "Juniper", purpose: "visit_results", purpose_note: null, provider_user_id: "p1", provider_name: "Dr Avery",
  created_at: "2026-12-08T10:00:00+00:00", documents: [{ id: "d1", kind: "vet_report", title: "Lameness exam", filename: "exam.pdf", mime_type: "application/pdf", byte_size: 10,
    uploaded_at: "2026-12-08T09:30:00+00:00" }] };
const OFF = () => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } }));
const serve = ({ prep, handoffs }) => api.get.mockImplementation((url) => (url === PREP ? prep() : url === HANDOFFS ? handoffs()
  : Promise.resolve({ data: url === "/horses/Juniper" ? HORSE : summary })));
const show = (address) => render(
  <MemoryRouter initialEntries={[address]}><Routes>
    <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
    <Route path="/my-horses/health/:horseId" element={<OwnerCareLedger purpose="health" />} />
  </Routes></MemoryRouter>,
);
const asked = (path) => api.get.mock.calls.some(([url]) => url === path);

beforeEach(() => { api.get.mockReset(); });

test("while both are switched off (their routes answer 404) the owner's pages show nothing new", async () => {
  serve({ prep: OFF, handoffs: OFF });
  const care = show("/owner/horses/Juniper");
  await waitFor(() => expect(asked(PREP)).toBe(true));
  await waitFor(() => expect(asked(HANDOFFS)).toBe(true));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("owner-visit-prep")).toBeNull();
  expect(screen.queryByTestId("owner-document-handoffs")).toBeNull();
  care.unmount();
  api.get.mockClear();
  show("/my-horses/health/Juniper");
  await screen.findByTestId("owner-purpose-health");
  await waitFor(() => expect(asked(HANDOFFS)).toBe(true));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("owner-document-handoffs")).toBeNull();
});

test("visit prep shows on the horse's care page", async () => {
  serve({ prep: () => Promise.resolve({ data: { items: [LIST] } }), handoffs: OFF });
  show("/owner/horses/Juniper");
  expect(await screen.findByTestId("owner-visit-prep")).toHaveTextContent("Any lameness?");
});

test.each([
  ["on the horse's care page", "/owner/horses/Juniper"],
  ["in the health view", "/my-horses/health/Juniper"],
])("documents handed to the owner show with the horse's documents %s, for this horse only", async (_, address) => {
  serve({ prep: OFF, handoffs: () => Promise.resolve({ data: { items: [HANDOFF, { ...HANDOFF, id: "pdh2", horse_id: "Other", horse_name: "Other",
    documents: [{ ...HANDOFF.documents[0], id: "d2", title: "Someone else's exam" }] }] } }) });
  show(address);
  const card = await screen.findByTestId("owner-document-handoffs");
  expect(card).toHaveTextContent("Lameness exam");
  expect(card).not.toHaveTextContent("Someone else's exam");
  expect(screen.getAllByTestId("owner-document-handoffs")).toHaveLength(1);
});
