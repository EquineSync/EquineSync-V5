// FF-46-R002: the horse's provider visits offer each provider's service menu on the owner side's own view only. A
// manager's preview of this page never offers it (an offered menu implies no staff permission).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
const mockVisits = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/OwnerProviderVisitsPanel", () => (props) => { mockVisits(props); return null; });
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

const fixture = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [],
  visible_sections: { identity: { name: "Juniper" } }, recent_owner_requests: [], training_summary: {} };
const show = () => render(<MemoryRouter initialEntries={["/owner/horses/Juniper"]}><Routes>
  <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: fixture }); });

test.each([
  ["horse_owner", true], ["rider", true], ["parent", true], ["admin", false], ["barn_manager", false],
])("%s: the visits panel offers service menus: %s", async (role, offered) => {
  mockActor = { id: "someone", role, barn_id: "barn-a", workspace: "barn" };
  show();
  await screen.findByTestId("owner-care-ledger");
  expect(mockVisits).toHaveBeenCalled();
  expect(mockVisits.mock.calls.at(-1)[0]).toEqual({ horseId: "Juniper", requestServices: offered });
});
