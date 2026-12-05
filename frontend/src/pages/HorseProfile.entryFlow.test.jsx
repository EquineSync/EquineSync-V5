// FF-06-R009 (acceptance FF-06-AC009): open Horses with a filter, go into a horse, open a tab, use the title, use Back,
// then open the same deep link as Pat, who has no access. The real BackLink and origin tracker are mounted.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

let mockUser;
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
jest.mock("../components/CuratedTimeline", () => stub("timeline"));
jest.mock("../components/HorseOwnerUpdates", () => stub("updates"));
jest.mock("../components/LeaseeGrantsPanel", () => stub("leasee"));
jest.mock("../components/HorseLedgerAccessPanel", () => stub("ledger"));
jest.mock("../components/HorseRelationshipsPanel", () => stub("relationships"));
jest.mock("../components/StallRestPanel", () => stub("stall-rest"));
jest.mock("../components/HorseFeedPanel", () => stub("feed"));
jest.mock("../components/HorseIdentityPanel", () => stub("identity-panel"));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };

function Where() { const { pathname, search } = useLocation(); return <output data-testid="where">{pathname}{search}</output>; }
// The Horses list keeps its search in the address (Horses.jsx); this stands in for it.
function Roster() { return <><h1>Horses</h1><Link to="/horses/h-1">Bella</Link></>; }
const app = (entry, identity) => render(
  <MemoryRouter initialEntries={[entry]}>
    <NavigationOriginTracker identity={identity} />
    <Routes>
      <Route path="/horses" element={<Roster />} />
      <Route path="/horses/:id" element={<HorseProfile />} />
    </Routes>
    <Where />
  </MemoryRouter>,
);

beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockReset();
});

test("a barn manager goes from a filtered list into a horse's timeline, and title and Back return home and to the filter", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] }));
  app("/horses?q=bel", "mgr-1:barn_manager");
  fireEvent.click(screen.getByText("Bella"));
  await screen.findByTestId("horse-tab-strip");
  fireEvent.click(screen.getByTestId("tab-timeline"));
  expect(screen.getByTestId("where")).toHaveTextContent("/horses/h-1?tab=timeline");
  expect(await screen.findByTestId("stub-timeline")).toBeInTheDocument();
  expect(screen.getByTestId("feature-home-title")).toHaveAttribute("href", "/horses");
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/horses?q=bel");
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/horses?q=bel");
});

test("Pat, staff at another barn, opens the same deep link and gets no horse and a safe way home", async () => {
  mockUser = { id: "pat", role: "barn_manager", barn_id: "barn-b" };
  api.get.mockImplementation(() => Promise.reject(Object.assign(new Error("404"), { response: { status: 404 } })));
  app("/horses/h-1?tab=timeline", "pat:barn_manager");
  expect(await screen.findByText("This horse isn't available to you")).toBeInTheDocument();
  expect(screen.getByTestId("unavailable-home")).toBeInTheDocument();
  expect(screen.getByTestId("unavailable-feature-home")).toHaveAttribute("href", "/horses");
  expect(screen.queryByText("Bella")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-tab-strip")).not.toBeInTheDocument();
});
// A person with no staff role at all (an unrelated owner, say) never reaches this page: App.js sends them to Forbidden,
// which has a home link. Their deep link to an owner page is OwnerCareLedger.entry.test.jsx's refusal case.

test("staff reach the horse's training week from its Training tab", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  const days = Array.from({ length: 7 }, (_, i) => ({ date: `2026-11-${23 + i}`, sessions: [], review: null }));
  api.get.mockImplementation(path => {
    if (path === "/horses/h-1") return Promise.resolve({ data: HORSE });
    if (path === "/rider-health/horses/h-1/ride-entries") return Promise.resolve({ data: { entries: [] } });
    if (path === "/training/loggable-horses") return Promise.resolve({ data: { date: "2026-11-24" } });
    if (path === "/horses/h-1/training-week") return Promise.resolve({ data: {
      horse: { id: "h-1", name: "Bella" }, week_of: "2026-11-23", days, barn_timezone: "America/Chicago", limits: []
    } });
    return Promise.resolve({ data: [] });
  });
  app("/horses?q=bel", "mgr-1:barn_manager");
  fireEvent.click(screen.getByText("Bella"));
  fireEvent.click(await screen.findByTestId("tab-training"));
  await screen.findByText("No training programs for this horse yet.");
  expect(await screen.findByRole("heading", { name: "Training week" })).toBeVisible();
  expect(screen.getByTestId("where")).toHaveTextContent("/horses/h-1?tab=training");
});
