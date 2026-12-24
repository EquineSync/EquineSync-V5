// FF-06-R003 (Q8): the horse page's history opens each entry where this page shows its record to this reader: its
// kind's tab, the life events above the tabs while they show, and the Identity tab for barn management only.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

let mockUser = { id: "tr-1", role: "trainer", barn_id: "barn-a" };
let mockLifeShows = true;
const mockSamples = [{ id: "vet", category: "vet", event_type: "task.completed" },
  { id: "life", category: "identity", event_type: "life_fact.birth" },
  { id: "identity", category: "identity", event_type: "horse.correction_applied" },
  { id: "turnout", category: "turnout_out", event_type: "task.completed" }];
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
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
jest.mock("../components/HorsePhotoControl", () => stub("photo"));
jest.mock("../components/CuratedTimeline", () => ({ recordLink }) => (
  <ul data-testid="stub-timeline">{mockSamples.map((ev) => <li key={ev.id} data-testid={`opens-${ev.id}`}>{String(recordLink ? recordLink(ev) : "no-links")}</li>)}</ul>));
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
jest.mock("../components/LifeEventsPanel", () => {
  const { useEffect } = require("react");
  return function MockLife({ onShown }) {
    useEffect(() => { if (onShown) onShown(mockLifeShows); }, [onShown]);
    return mockLifeShows ? <div data-testid="stub-life-events" /> : null;
  };
});

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
const mount = () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : url.endsWith("/identity/authority") ? {} : [] }));
  return render(<MemoryRouter initialEntries={["/horses/h-1?tab=timeline"]}><Routes>
    <Route path="/horses/:id" element={<HorseProfile />} /></Routes></MemoryRouter>);
};
const opens = (id) => screen.getByTestId(`opens-${id}`).textContent;
beforeEach(() => { api.get.mockReset(); mockLifeShows = true; mockUser = { id: "tr-1", role: "trainer", barn_id: "barn-a" }; });

test("a trainer's history opens vet entries on Health and life events above, never identity, never a turnout", async () => {
  mount();
  await screen.findByTestId("stub-timeline");
  expect(opens("vet")).toBe("/horses/h-1?tab=health");
  await waitFor(() => expect(opens("life")).toBe("/horses/h-1?tab=timeline#life-events"));   // once the panel shows
  expect(opens("identity")).toBe("null");
  expect(opens("turnout")).toBe("null");
});

test("barn management's history opens identity entries on the Identity tab", async () => {
  mockUser = { id: "m-1", role: "barn_manager", barn_id: "barn-a" };
  mount();
  await screen.findByTestId("stub-timeline");
  expect(opens("identity")).toBe("/horses/h-1?tab=identity");
});

test("life events open nothing while their panel is hidden, and the panel is the life-events landing", async () => {
  mockLifeShows = false;
  const { unmount } = mount();
  await screen.findByTestId("stub-timeline");
  expect(opens("life")).toBe("null");
  expect(opens("vet")).toBe("/horses/h-1?tab=health");   // the page links what it shows
  unmount();
  mockLifeShows = true;
  const { container } = mount();
  await screen.findByTestId("stub-life-events");
  expect(within(container.querySelector("#life-events")).getByTestId("stub-life-events")).toBeInTheDocument();
});
