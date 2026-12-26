// FF-06-R011: the owner side reads the identity capability card on its horse's page, last on the page so it never
// moves a link's landing; a manager's preview of the page has none (they read it on the horse's Identity tab).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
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
jest.mock("../components/IdentityCapabilitiesCard", () => ({ horseId }) => <div data-testid="stub-capabilities">{horseId}</div>);
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

const ledger = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [], visible_sections: { identity: { name: "Juniper" } },
  recent_owner_requests: [], training_summary: {} };
const show = (entry = "/owner/horses/Juniper") => render(<MemoryRouter initialEntries={[entry]}><Routes>
  <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(() => Promise.resolve({ data: ledger }));
});

test("the owner reads the card, after every section a link can land on", async () => {
  mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
  const { container } = show();
  const card = await screen.findByTestId("stub-capabilities");
  expect(card).toHaveTextContent("Juniper");
  for (const id of ["care-history", "passport", "relationships", "ledger-access"]) {
    const landing = container.querySelector(`#${id}`);
    expect(landing).not.toBeNull();
    expect(landing.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  }
});

test("a manager's preview of the owner page has no card", async () => {
  mockActor = { id: "mgr", role: "barn_manager", barn_id: "barn-a", workspace: "barn" };
  show();
  expect(await screen.findByTestId("owner-care-status")).toBeInTheDocument();
  expect(screen.queryByTestId("stub-capabilities")).not.toBeInTheDocument();
});

test("a purpose page (health) has no card", async () => {
  mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
  render(<MemoryRouter initialEntries={["/my-horses/health/Juniper"]}><Routes>
    <Route path="/my-horses/health/:horseId" element={<OwnerCareLedger purpose="health" />} /></Routes></MemoryRouter>);
  expect(await screen.findByTestId("owner-purpose-health")).toBeInTheDocument();
  expect(screen.queryByTestId("stub-capabilities")).not.toBeInTheDocument();
});
