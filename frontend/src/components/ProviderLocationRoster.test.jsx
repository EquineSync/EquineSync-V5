// FF-26-R001: the provider's complete roster by location, in the shape core/provider_roster.location_roster returns.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import ProviderLocationRoster from "./ProviderLocationRoster";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const ROSTER = "/service-provider/roster";
const service = (over = {}) => ({ category: "farrier", source: "assignment", last_service_date: "2026-11-02", next_due_date: "2026-12-14", ...over });
const horse = (id, name, over = {}) => ({ id, barn_id: "b1", name, breed: "Hanoverian", age: 9, sex: "gelding", status: "active",
  discipline: "dressage", allergies: [], services: [service()], ...over });
const ROWS = {
  complete: true, horse_count: 3, location_count: 2,
  locations: [
    { barn_id: "b1", barn_name: "Hillside Barn", horse_count: 2, horses: [
      horse("h_comet_aaaaaa", "Comet", { allergies: ["penicillin"] }),
      horse("h_comet_bbbbbb", "Comet", { services: [service({ category: "vet", source: "fd27_grant", last_service_date: null, next_due_date: null })] }),
    ] },
    { barn_id: "b2", barn_name: "River Farm", horse_count: 1, horses: [horse("h_dart", "Dart", { barn_id: "b2" })] },
  ],
};
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });

beforeEach(() => { jest.clearAllMocks(); });

describe("where the switch is off nothing new shows", () => {
  test.each([
    ["a 404 (the switch is off)", () => Promise.reject(refused(404, "Not found"))],
    ["a refusal", () => Promise.reject(refused(403, "Service provider account required"))],
    ["a server error", () => Promise.reject(Object.assign(new Error("status 500"), { response: { status: 500, data: "Internal Server Error" } }))],
    ["a lost connection", () => Promise.reject(new Error("Network Error"))],
    ["an answer that is not a roster", () => Promise.resolve({ data: { items: [] } })],
  ])("%s shows nothing", async (_, answer) => {
    api.get.mockImplementation(answer);
    const { container } = render(<ProviderLocationRoster />);
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(ROSTER, {}));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(container).toBeEmptyDOMElement();
  });
});

test("lists every horse under the barn it is in, with what the provider is shared for", async () => {
  api.get.mockResolvedValue({ data: ROWS });
  render(<ProviderLocationRoster />);
  expect(await screen.findByTestId("provider-roster-count")).toHaveTextContent("3 horses at 2 locations");
  expect(screen.getByTestId("provider-roster-location-b1")).toHaveTextContent("Hillside Barn · 2 horses");
  expect(screen.getByTestId("provider-roster-location-b2")).toHaveTextContent("River Farm · 1 horse");
  const dart = screen.getByTestId("provider-roster-horse-h_dart");
  expect(dart).toHaveTextContent("Hanoverian · gelding · age 9 · dressage · active");
  expect(screen.getByTestId("provider-roster-service-h_dart")).toHaveTextContent(/^Farrier · Barn-approved access · last service .+ · next due .+$/);
  expect(screen.getByTestId("provider-roster-service-h_comet_bbbbbb")).toHaveTextContent(/^Vet · Ledger access$/);   // names nobody: the roster does not say who made the share
  expect(screen.getByTestId("provider-roster-horse-h_comet_aaaaaa")).toHaveTextContent("Allergies: penicillin");
});

test("two horses with the same name stay two rows, and each says which record it is", async () => {
  api.get.mockResolvedValue({ data: ROWS });
  render(<ProviderLocationRoster />);
  expect(await screen.findByTestId("provider-roster-ref-h_comet_aaaaaa")).toHaveTextContent("record …aaaaaa");
  expect(screen.getByTestId("provider-roster-ref-h_comet_bbbbbb")).toHaveTextContent("record …bbbbbb");
  expect(screen.queryByTestId("provider-roster-ref-h_dart")).toBeNull();
});

test("a roster too large to show completely is refused in the server's words, never cut", async () => {
  api.get.mockRejectedValue(refused(503, { code: "roster_too_large",
    message: "This roster is larger than 5000 grants; it cannot be shown completely here. Contact support." }));
  render(<ProviderLocationRoster />);
  expect(await screen.findByTestId("provider-roster-too-large")).toHaveTextContent("cannot be shown completely here");
  expect(screen.queryByTestId("provider-roster-count")).toBeNull();
});

test("an empty roster says nothing is shared right now", async () => {
  api.get.mockResolvedValue({ data: { complete: true, horse_count: 0, location_count: 0, locations: [] } });
  render(<ProviderLocationRoster />);
  expect(await screen.findByTestId("provider-roster-empty")).toHaveTextContent("No horses are shared with you right now.");
});

test("horses that are not at a barn are listed apart, and say so", async () => {
  api.get.mockResolvedValue({ data: { complete: true, horse_count: 2, location_count: 2, locations: [
    { barn_id: "b1", barn_name: null, horse_count: 1, horses: [horse("h_dart", "Dart")] },
    { barn_id: null, barn_name: null, horse_count: 1, horses: [horse("h_nomad", "Nomad", { barn_id: null })] },
  ] } });
  render(<ProviderLocationRoster />);
  expect(await screen.findByTestId("provider-roster-location-none")).toHaveTextContent("Not at a barn · 1 horse");
  expect(screen.getByTestId("provider-roster-location-none")).toHaveTextContent("Nomad");
  expect(screen.getByTestId("provider-roster-location-b1")).toHaveTextContent("A barn · 1 horse");   // a barn whose name is not shown
  expect(screen.getByTestId("provider-roster")).toHaveTextContent("under the barn it is in now (or apart, if it is not at a barn)");
});
