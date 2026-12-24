// Owner notices PR 1 (FF-41-R003, #1700 7904421907): the owner's horse page has a short Incidents part, and an
// incident notice's link (#incidents) lands on it.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
let mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
import { api } from "../lib/api";
import OwnerCareLedger from "./OwnerCareLedger";

const summary = { horse_id: "horse-b", care_status: "all_clear", summary_cards: [],
  visible_sections: { identity: { name: "Comet" } }, training_summary: {}, recent_owner_requests: [] };
const incident = { id: "inc_1", horse_id: "horse-b", type: "kick", severity: "mild", title: "Kicked in the field",
  description: "Small swelling", occurred_at: "2026-12-20T09:00:00Z", status: "open" };
const mount = (entry, purpose = null) => render(<MemoryRouter initialEntries={[entry]}><Routes>
  <Route path="/owner/horses/:horseId" element={<OwnerCareLedger purpose={purpose} />} /></Routes></MemoryRouter>);
let scrolled;
beforeEach(() => {
  jest.clearAllMocks();
  scrolled = [];
  Element.prototype.scrollIntoView = function scrollIntoView() { scrolled.push(this.id); };
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/incidents" ? [incident] : summary }));
});

test("the horse's incidents are on its page, read for that horse", async () => {
  const { container } = mount("/owner/horses/horse-b");
  await waitFor(() => expect(screen.queryByTestId("owner-incident-inc_1")).toBeInTheDocument());
  expect(screen.getByTestId("owner-incident-inc_1")).toHaveTextContent("Kicked in the field");
  expect(container.querySelector("section#incidents")).toContainElement(screen.getByTestId("owner-incident-inc_1"));
  expect(api.get).toHaveBeenCalledWith("/incidents", expect.objectContaining({ params: { horse_id: "horse-b" } }));
});

test("an incident notice's link lands on the Incidents part", async () => {
  mount("/owner/horses/horse-b#incidents");
  await screen.findByTestId("owner-incident-inc_1");
  await waitFor(() => expect(scrolled).toContain("incidents"));
});

test("a page for one purpose leaves the Incidents part to the full horse page", async () => {
  mount("/owner/horses/horse-b?from=training", "training");
  await screen.findByTestId("owner-purpose-training");
  expect(screen.queryByTestId("owner-incidents")).not.toBeInTheDocument();
  expect(api.get.mock.calls.some(([path]) => path === "/incidents")).toBe(false);
});
