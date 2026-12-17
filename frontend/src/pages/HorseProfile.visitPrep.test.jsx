// FF-26-R004: a provider's visit prep for a horse shows on the horse's Overview, where its people already go.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
jest.mock("../components/HorseIdentityPanel", () => stub("identity"));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));

const HORSE = { id: "h-1", barn_id: "barn-a", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
const PREP = "/horses/h-1/visit-prep";
const LIST = { id: "pvpl1", template_name: "Farrier visit", horse_id: "h-1", horse_name: "Bella", barn_id: "barn-a", day: "2026-12-14", status: "open",
  created_at: "2026-12-10T09:00:00+00:00", label: "Visit prep", professional: { user_id: "p1", name: "Dr Avery" },
  tasks: [], readiness: [{ key: "i1", label: "Any lameness?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }], reminders: [] };
const serve = (prep) => api.get.mockImplementation((url) => (url === PREP ? prep() : Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] })));
const mount = () => render(
  <MemoryRouter initialEntries={["/horses/h-1"]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockReset();
});

test("while visit prep is switched off (the route answers 404) the Overview shows nothing new", async () => {
  serve(() => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } })));
  mount();
  await screen.findByText("Bella");
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === PREP)).toBe(true));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("horse-visit-prep")).toBeNull();
});

test("a visit prep list shows on the Overview, and only there", async () => {
  serve(() => Promise.resolve({ data: { items: [LIST] } }));
  mount();
  expect(await screen.findByTestId("horse-visit-prep")).toHaveTextContent("Any lameness?");
  fireEvent.click(screen.getByRole("button", { name: "Feed" }));
  expect(screen.queryByTestId("horse-visit-prep")).toBeNull();
});

test.each([
  ["a manager of the horse's barn is offered an answer", { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" }, true],
  ["a groom of the horse's barn is not", { id: "groom-1", role: "groom", barn_id: "barn-a" }, false],
])("%s", async (_, user, offered) => {
  mockUser = user;
  api.get.mockImplementation((url) => (url === PREP ? Promise.resolve({ data: { items: [LIST] } })
    : Promise.resolve({ data: url === "/horses/h-1" ? { ...HORSE, barn_id: "barn-a" } : [] })));
  mount();
  await screen.findByTestId("horse-visit-prep-question-pvpl1-i1");
  expect(Boolean(screen.queryByTestId("horse-visit-prep-answer-pvpl1-i1-open"))).toBe(offered);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(api.get.mock.calls.filter(([url]) => url === "/horses/h-1")).toHaveLength(1);   // the page says who may answer: the panel does not read the horse again
});
