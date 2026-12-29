// FF-06-R011: barn management reads the identity capability card on the horse's Identity tab; a trainer, who only asks
// the owner, does not.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

let mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => null },
  fmtDate: (v) => String(v),
  money: (v) => String(v),
}));
const stub = (name) => () => <div data-testid={`stub-${name}`} />;
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: stub("tack") }));
jest.mock("../components/EquipmentComparisonCard", () => stub("equipment"));
jest.mock("../components/TackRecommendationsCard", () => ({ TrainerTackCard: stub("trainer-tack") }));
jest.mock("../components/RecurringSuppliesCard", () => ({ StaffSuppliesCard: stub("supplies") }));
jest.mock("./HorseStays", () => ({ ArrivalEntryLink: stub("arrival") }));
jest.mock("../components/BackLink", () => stub("back"));
jest.mock("../components/CuratedTimeline", () => stub("timeline"));
jest.mock("../components/HorseOwnerUpdates", () => stub("updates"));
jest.mock("../components/LeaseeGrantsPanel", () => stub("leasee"));
jest.mock("../components/HorseLedgerAccessPanel", () => stub("ledger"));
jest.mock("../components/HorseRelationshipsPanel", () => stub("relationships"));
jest.mock("../components/StallRestPanel", () => stub("stall-rest"));
jest.mock("../components/HorseFeedPanel", () => stub("feed"));
jest.mock("../components/HorseIdentityPanel", () => stub("identity-panel"));
jest.mock("../components/HorseIdentityEdit", () => stub("identity-edit"));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));
jest.mock("../components/IdentityCapabilitiesCard", () => ({ horseId }) => <div data-testid="stub-capabilities">{horseId}</div>);

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
const mount = (entry = "/horses/h-1?tab=identity") => render(
  <MemoryRouter initialEntries={[entry]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  api.get.mockReset();
  // The horse, and a trainer's identity authority (the server lets a trainer ask); every list is empty.
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : url.endsWith("/identity/authority") ? {} : [] }));
});

test.each(["barn_manager", "barn_owner", "admin"])("%s reads the card on the Identity tab, beside the identity panel", async (role) => {
  mockUser = { id: "mgr-1", role, barn_id: "barn-a" };
  mount();
  expect(await screen.findByTestId("stub-capabilities")).toHaveTextContent("h-1");
  expect(screen.getByTestId("stub-identity-panel")).toBeInTheDocument();
});

test("the card is on the Identity tab only", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  mount("/horses/h-1");
  await screen.findByText("Bella");
  expect(screen.queryByTestId("stub-capabilities")).not.toBeInTheDocument();
});

test("a trainer, who asks the owner from the Identity tab, has no card", async () => {
  mockUser = { id: "tr-1", role: "trainer", barn_id: "barn-a" };
  mount();
  expect(await screen.findByTestId("stub-identity-edit")).toBeInTheDocument();
  expect(screen.queryByTestId("stub-capabilities")).not.toBeInTheDocument();
});
