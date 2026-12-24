// FF-06-R010 (a): the owner side is offered Edit Details on its horse's page, and the link opens the editor's own page.
// A manager's preview of the page isn't (they edit from the horse's page), nor is a purpose page.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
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
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

const ledger = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [], visible_sections: { identity: { name: "Juniper" } },
  recent_owner_requests: [], training_summary: {} };
const show = (entry = "/owner/horses/Juniper", purpose = null) => render(<MemoryRouter initialEntries={[entry]}><Routes>
  <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
  <Route path="/my-horses/health/:horseId" element={<OwnerCareLedger purpose={purpose} />} />
  <Route path="/horses/:id/details" element={<div data-testid="editor-page" />} />
</Routes></MemoryRouter>);

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(() => Promise.resolve({ data: ledger }));
});

test.each(["horse_owner", "parent", "rider"])("%s is offered Edit Details, and it opens the editor's page", async (role) => {
  mockActor = { id: "alex", role, barn_id: "barn-a", workspace: "barn" };
  show();
  const link = await screen.findByTestId("owner-profile-edit-link");
  expect(link).toHaveTextContent(/^Edit Details$/);
  expect(link).toHaveAttribute("href", "/horses/Juniper/details");
  fireEvent.click(link);
  expect(await screen.findByTestId("editor-page")).toBeInTheDocument();
});

test.each(["barn_manager", "admin"])("a manager's preview (%s) is not offered it", async (role) => {
  mockActor = { id: "mgr", role, barn_id: "barn-a", workspace: "barn" };
  show();
  expect(await screen.findByTestId("owner-care-status")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-profile-edit-link")).not.toBeInTheDocument();
});

test("a purpose page (health) is not offered it", async () => {
  mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
  show("/my-horses/health/Juniper", "health");
  expect(await screen.findByTestId("owner-purpose-health")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-profile-edit-link")).not.toBeInTheDocument();
});
