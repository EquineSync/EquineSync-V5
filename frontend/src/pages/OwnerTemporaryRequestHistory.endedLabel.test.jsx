import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import OwnerHorses from "./OwnerHorses";
import { activeBarn, api } from "../lib/api";

// G-079 (FF-46-R005): an approved service whose approved dates have passed reads "Approved · Ended", where it read
// "Approved" alone above "This request has ended…". "Ended" shows exactly where that sentence shows.
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: () => null }));
jest.mock("../components/EquipmentComparisonCard", () => () => null);
jest.mock("../components/TackLoansCard", () => () => null);
jest.mock("../components/OwnerTackCard", () => () => null);
jest.mock("../components/TackRecommendationsCard", () => ({ MyTackRecommendations: () => null }));
jest.mock("../components/RecurringSuppliesCard", () => ({ RecurringOrdersCard: () => null }));

const endedCopy = "This request has ended. Nothing was restored or marked done automatically; check the horse's current instructions and the approved arrangement afterward.";
const horses = [{ id: "fern", name: "fern", owned: true }];
const service = { id: "service1", horse_id: "fern", kind: "service", status: "approved", phase: "ended",
  decision: { approved_dates: { start_date: "2026-12-10", end_date: "2026-12-13" }, approved_arrangement: "Synthetic arrangement" } };
const response = items => ({ data: { items } });
let read;
beforeEach(() => {
  jest.resetAllMocks();
  activeBarn.set("b1");
  mockUser = { id: "owner1", role: "horse_owner", barn_id: "b1", minor_status: "adult" };
  read = jest.fn().mockResolvedValue(response([service]));
  api.get.mockImplementation((url, config) => {
    if (url === "/owner/horses") return Promise.resolve(response(horses));
    if (url.endsWith("/options")) return Promise.resolve({ data: { horse_id: url.split("/")[2], may_ask: false, why_not: "minor",
      providers: [], documents: [], max_documents: 10 } });
    return url === "/temporary-requests/capabilities" ? Promise.resolve({ data: { available: true } }) : read(url, config);
  });
});
const open = async rows => {
  read.mockResolvedValue(response(rows));
  render(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  const region = await screen.findByRole("region", { name: "Temporary request history" });
  fireEvent.change(within(region).getByLabelText("Horse"), { target: { value: "fern" } });
  return region;
};

test("an approved service whose dates have passed reads Approved · Ended, beside the sentence that says so", async () => {
  const region = await open([service]);
  const sentence = await within(region).findByText(endedCopy);
  const item = sentence.closest("li");
  const status = within(item).getByText("Approved");
  expect(status).toHaveTextContent("Approved · Ended");
  expect(within(item).getByTestId("temporary-request-service1-ended")).toHaveTextContent("Ended");
});

test.each([
  ["in effect", { phase: "in_effect" }],
  ["upcoming", { phase: "upcoming" }],
  ["with no phase", { phase: undefined }],
  ["declined", { status: "declined", phase: "ended" }],
  ["withdrawn", { status: "withdrawn", phase: "ended" }],
  ["a care change", { kind: "care_change", phase: "ended" }],
])("a request %s does not read Ended", async (_name, fields) => {
  const region = await open([{ ...service, ...fields }]);
  await within(region).findByText(/Synthetic arrangement/);
  expect(within(region).queryByTestId("temporary-request-service1-ended")).toBeNull();
  expect(region).not.toHaveTextContent("Ended");
  expect(region).not.toHaveTextContent(endedCopy);
});
