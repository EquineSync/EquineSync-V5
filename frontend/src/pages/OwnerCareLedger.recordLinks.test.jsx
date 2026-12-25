// FF-06-R003 (Q8): the owner page's history opens a vet entry on the Health section's records, a life event on its
// panel and an identity or passport entry on the passport, each only while it shows on this page.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
let mockLifeShows = true;
let mockPassportShows = true;
const mockSamples = [{ id: "vet", category: "vet", event_type: "task.completed" },
  { id: "life", category: "identity", event_type: "life_fact.death" },
  { id: "passport", category: "identity", event_type: "horse.passport_recorded" },
  { id: "merge", category: "identity", event_type: "horse.merge_applied" },
  { id: "meds", category: "medication", event_type: "task.completed" }];
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
jest.mock("../components/TrustWorkflowPanel", () => () => null);
jest.mock("../components/OwnerWellbeingPanel", () => () => null);
jest.mock("../components/CompactBillingCard", () => () => null);
jest.mock("../components/CuratedTimeline", () => ({ recordLink }) => (
  <ul data-testid="stub-timeline">{mockSamples.map((ev) => <li key={ev.id} data-testid={`opens-${ev.id}`}>{String(recordLink ? recordLink(ev) : "no-links")}</li>)}</ul>));
jest.mock("../components/LifeEventsPanel", () => {
  const { useEffect } = require("react");
  return function MockLife({ onShown }) {
    useEffect(() => { if (onShown) onShown(mockLifeShows); }, [onShown]);
    return mockLifeShows ? <div data-testid="stub-life-events" /> : null;
  };
});
jest.mock("../components/HorsePassportView", () => {
  const { useEffect } = require("react");
  return function MockPassport({ onShown }) {
    useEffect(() => { if (onShown) onShown(mockPassportShows); }, [onShown]);
    return mockPassportShows ? <div data-testid="stub-passport" /> : null;
  };
});
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

const ledger = (vet) => ({ horse_id: "Juniper", care_status: "all_clear", summary_cards: [], recent_owner_requests: [], training_summary: {},
  visible_sections: { identity: { name: "Juniper" }, health: { vet_records_recent: vet } } });
const show = (vet = [{ id: "v1", title: "Coggins" }]) => {
  api.get.mockImplementation(() => Promise.resolve({ data: ledger(vet) }));
  return render(<MemoryRouter initialEntries={["/owner/horses/Juniper"]}><Routes>
    <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
};
const opens = (id) => screen.getByTestId(`opens-${id}`).textContent;
beforeEach(() => { jest.clearAllMocks(); mockLifeShows = true; mockPassportShows = true; });

test("the owner's history opens vet, life and passport entries where they show, and nothing for a merge or a dose", async () => {
  const { container } = show();
  await screen.findByTestId("stub-life-events");
  await screen.findByTestId("stub-passport");
  expect(opens("vet")).toBe("/owner/horses/Juniper#care-health");
  expect(opens("life")).toBe("/owner/horses/Juniper#life-events");
  expect(opens("passport")).toBe("/owner/horses/Juniper#passport");
  expect(opens("merge")).toBe("null");
  expect(opens("meds")).toBe("null");
  expect(container.querySelector("#life-events")).not.toBeNull();
  expect(within(container.querySelector("#life-events")).getByTestId("stub-life-events")).toBeInTheDocument();
  expect(container.querySelector("#care-health")).not.toBeNull();
});

test("nothing opens on a section that isn't showing", async () => {
  mockLifeShows = false;
  mockPassportShows = false;
  show([]);
  await screen.findByTestId("stub-timeline");
  expect(opens("vet")).toBe("null");
  expect(opens("life")).toBe("null");
  expect(opens("passport")).toBe("null");
});
