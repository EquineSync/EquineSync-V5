// FF-46-R002: the owner side's service requests are their own section on the owner horse page, beside the provider
// visits and behind their own reads; the providers to ask are those the visits panel reports. A manager's preview of
// this page never offers the section (an offered menu implies no staff permission).
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
const mockVisits = jest.fn();
const mockServices = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/OwnerProviderVisitsPanel", () => (props) => { mockVisits(props); return null; });
jest.mock("../components/OwnerProviderServices", () => (props) => { mockServices(props); return null; });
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
])("%s: the service requests section is offered: %s", async (role, offered) => {
  mockActor = { id: "someone", role, barn_id: "barn-a", workspace: "barn" };
  show();
  await screen.findByTestId("owner-care-ledger");
  expect(mockVisits.mock.calls.at(-1)[0]).toEqual({ horseId: "Juniper", onProviders: expect.any(Function) });
  if (offered) expect(mockServices.mock.calls.at(-1)[0]).toEqual({ horseId: "Juniper", providers: [] });
  else expect(mockServices).not.toHaveBeenCalled();
});

test("the providers the visits panel reports are the ones offered; none before it reports", async () => {
  mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
  show();
  await screen.findByTestId("owner-care-ledger");
  expect(mockServices.mock.calls.at(-1)[0].providers).toEqual([]);
  act(() => mockVisits.mock.calls.at(-1)[0].onProviders([{ id: "p1", name: "Dr Avery" }]));
  expect(mockServices.mock.calls.at(-1)[0]).toEqual({ horseId: "Juniper", providers: [{ id: "p1", name: "Dr Avery" }] });
});
