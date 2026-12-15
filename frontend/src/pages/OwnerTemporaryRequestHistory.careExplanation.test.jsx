import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import OwnerHorses from "./OwnerHorses";
import { activeBarn, api } from "../lib/api";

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

const copy = "Care-instruction changes follow care approval: record this change through the horse's care plan. Nothing here changed the horse's instructions.";
const horses = ["fern", "rowan"].map(id => ({ id, name: id, owned: true }));
const care = { id: "care1", horse_id: "fern", kind: "care_change", status: "care_approval_needed",
  note: "Synthetic private note", instructions: "Synthetic private instructions",
  requested: "Synthetic private request", decision: { reason: "Synthetic private reason" } };
const response = items => ({ data: { items } });
const path = id => "/horses/" + id + "/temporary-requests";
const page = () => <MemoryRouter><OwnerHorses /></MemoryRouter>;
const history = () => screen.findByRole("region", { name: "Temporary request history" });
const select = (region, id) => fireEvent.change(within(region).getByLabelText("Horse"), { target: { value: id } });
let read;
beforeEach(() => {
  jest.resetAllMocks();
  activeBarn.set("b1");
  mockUser = { id: "owner1", role: "horse_owner", barn_id: "b1", minor_status: "adult" };
  read = jest.fn().mockResolvedValue(response([care]));
  api.get.mockImplementation((url, config) => url === "/owner/horses" ? Promise.resolve(response(horses)) : read(url, config));
});
afterEach(() => {
  for (const verb of ["post", "put", "patch", "delete"]) expect(api[verb]).not.toHaveBeenCalled();
  activeBarn.clear();
});

test("the selected horse receives fixed care-plan guidance only on its matching row in the original read", async () => {
  const pending = { ...care, id: "care2", status: "pending", note: copy };
  const service = { ...care, id: "svc", kind: "service", status: "approved", note: copy };
  read.mockResolvedValue(response([service, care, pending]));
  render(page()); const region = await history();
  expect(read).not.toHaveBeenCalled();
  select(region, "fern");
  const note = await within(region).findByText(copy);
  expect(note.closest("li")).toHaveTextContent("Care approval needed");
  expect(within(region).getAllByText(copy)).toHaveLength(1);
  expect(within(region).getByText("Approved").closest("li")).not.toHaveTextContent(copy);
  expect(within(region).getByText("Pending").closest("li")).not.toHaveTextContent(copy);
  expect(region).not.toHaveTextContent("Synthetic private");
  expect(read.mock.calls).toEqual([[path("fern"), expect.objectContaining({ _expectedUser: "owner1", _expectedBarn: "b1" })]]);
});

test("a malformed service row carrying the care status or copied note cannot announce a care change", async () => {
  read.mockResolvedValue(response([{ ...care, kind: "service", note: copy }]));
  render(page()); const region = await history(); select(region, "fern");
  await within(region).findByText("Care approval needed");
  expect(region).not.toHaveTextContent(copy);
  expect(read).toHaveBeenCalledTimes(1);
});

test("a matching care status returned under the wrong horse is withheld", async () => {
  render(page()); const region = await history(); select(region, "rowan");
  await within(region).findByRole("alert");
  expect(region).not.toHaveTextContent(copy);
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("rowan")]);
});

test.each([403, 404])("a %s read on a new selection clears previous guidance and hides server text", async status => {
  render(page()); const region = await history(); select(region, "fern");
  await within(region).findByText(copy);
  read.mockRejectedValueOnce({ response: { status, data: { detail: "Synthetic private refusal" } } });
  select(region, "rowan");
  await within(region).findByText(/aren't available/i);
  expect(region).not.toHaveTextContent(copy);
  expect(region).not.toHaveTextContent("Synthetic private");
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan")]);
});

test.each(["horse", "account", "barn"])("a late care row cannot restore the explanation after a %s switch", async dimension => {
  let finish;
  read.mockResolvedValueOnce(response([care])).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const view = render(page()); let region = await history();
  select(region, "fern");
  await within(region).findByText(copy);
  select(region, "rowan");
  expect(region).not.toHaveTextContent(copy);
  if (dimension === "account") mockUser = { ...mockUser, id: "owner2" };
  if (dimension === "barn") activeBarn.set("b2");
  if (dimension !== "horse") { view.rerender(page()); region = await history(); }
  read.mockResolvedValueOnce(response([{ ...care, id: "current", kind: "service", status: "pending" }]));
  select(region, "fern");
  await within(region).findByText("Pending");
  await act(async () => finish(response([{ ...care, horse_id: "rowan" }])));
  expect(region).toHaveTextContent("Pending");
  expect(region).not.toHaveTextContent(copy);
  expect(region).not.toHaveTextContent("Synthetic private");
  expect(read.mock.calls.map(([url]) => url)).toEqual([path("fern"), path("rowan"), path("fern")]);
});
