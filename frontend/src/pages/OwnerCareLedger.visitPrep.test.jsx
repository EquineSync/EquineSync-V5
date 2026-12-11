// FF-26-R004, the owner's side: a provider's visit prep shows on the horse's care page (/owner/horses/:horseId), the
// page an owner has whatever their role (App.js).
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
const LIST = { id: "pvpl1", template_name: "Farrier visit", horse_id: "Juniper", horse_name: "Juniper", barn_id: "barn-a", day: "2026-12-14", status: "open",
  created_at: "2026-12-10T09:00:00+00:00", label: "Visit prep", professional: { user_id: "p1", name: "Dr Avery" },
  tasks: [], readiness: [{ key: "i1", label: "Any lameness?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }], reminders: [] };
const OFF = () => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } }));
const serve = (prep) => api.get.mockImplementation((url) => (url === PREP ? prep()
  : Promise.resolve({ data: url === "/horses/Juniper" ? HORSE : summary })));
const show = () => render(
  <MemoryRouter initialEntries={["/owner/horses/Juniper"]}><Routes>
    <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
  </Routes></MemoryRouter>,
);
const asked = (path) => api.get.mock.calls.some(([url]) => url === path);

beforeEach(() => { api.get.mockReset(); });

test("while visit prep is switched off (its route answers 404) the owner's care page shows nothing new", async () => {
  serve(OFF);
  show();
  await waitFor(() => expect(asked(PREP)).toBe(true));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("owner-visit-prep")).toBeNull();
});

test("visit prep shows on the horse's care page, and the owner is offered an answer", async () => {
  serve(() => Promise.resolve({ data: { items: [LIST] } }));
  show();
  expect(await screen.findByTestId("owner-visit-prep")).toHaveTextContent("Any lameness?");
  expect(await screen.findByTestId("owner-visit-prep-answer-pvpl1-i1-open")).toHaveTextContent("Answer");
});
