import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";

// The tab strip. A manager's 16 tabs printed their labels over each other at 1280px: tap-44 sets a min-width, which
// replaces a flex item's default floor (its own text), so a full strip squeezed every tab towards 44px.
// jsdom lays nothing out, so these tests hold the classes that stop it and the strip's own scrolling;
// the widths themselves were measured in a browser.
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
jest.mock("../components/CarePreparationsPanel", () => ({ horseId, role, merged }) => (
  <div data-testid="stub-preparations">{`${horseId}:${role}${merged ? ":merged" : ""}`}</div>));
jest.mock("../components/HorseIdentityPanel", () => stub("identity"));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));

const HORSE = { id: "h-1", name: "Bella", discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay", height_hands: 16 };
const BASE = ["Overview", "Care Ledger", "Timeline", "Feed", "Training", "Health", "Injuries", "Medications", "Wellness", "Billing", "Owner"];
const MANAGER = [...BASE, "Identity", "Updates", "Leasee access", "Ledger access", "Relationships"];

const mount = (address = "/horses/h-1") => render(
  <MemoryRouter initialEntries={[address]}>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes>
  </MemoryRouter>,
);
const tabs = () => Array.from(screen.getByTestId("horse-tab-strip").querySelectorAll("button"));

// Where the browser would have drawn the strip and each tab, by test id; anything else is at the origin.
let rects = {};
const at = (left, right) => ({ left, right, top: 0, bottom: 44, width: right - left, height: 44, x: left, y: 0 });

beforeEach(() => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  rects = {};
  api.get.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] }));
  jest.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function rect() {
    return rects[this.getAttribute("data-testid")] || at(0, 0);
  });
});
afterEach(() => jest.restoreAllMocks());

test.each([
  ["a barn manager's 16 tabs", "barn_manager", MANAGER],
  ["a groom's 11 tabs", "groom", BASE],
])("%s each keep their own width on one line, in a strip that scrolls sideways", async (_label, role, expected) => {
  mockUser = { id: "u-1", role, barn_id: "barn-a" };
  mount();
  await screen.findByText("Bella");
  expect(tabs().map((b) => b.textContent)).toEqual(expected);
  tabs().forEach((b) => {
    // shrink-0 is what stops the overlap; whitespace-nowrap alone was already there when the labels overlapped.
    expect(b).toHaveClass("shrink-0", "whitespace-nowrap", "tap-44");
    // Focus order is the order on screen: nothing takes a tab out of it or moves it.
    expect(b).not.toHaveAttribute("tabindex");
  });
  expect(screen.getByTestId("horse-tab-strip")).toHaveClass("overflow-x-auto");
  expect(tabs()[0].parentElement).toHaveClass("flex", "w-max");
});

test("a link to a tab past the right edge scrolls the strip to it, clear of the edge fade", async () => {
  rects = { "horse-tab-strip": at(280, 1240), "tab-relationships": at(1560, 1690) };
  mount("/horses/h-1?tab=relationships");
  await screen.findByText("Bella");
  expect(await screen.findByTestId("stub-relationships")).toBeInTheDocument();
  expect(screen.getByTestId("horse-tab-strip").scrollLeft).toBe(1690 - 1240 + 32);
});

test("choosing a tab that sits past the left edge scrolls the strip back to it", async () => {
  mount();
  await screen.findByText("Bella");
  const strip = screen.getByTestId("horse-tab-strip");
  strip.scrollLeft = 600;
  rects = { "horse-tab-strip": at(280, 1240), "tab-care ledger": at(180, 290) };
  fireEvent.click(screen.getByTestId("tab-care ledger"));
  expect(await screen.findByTestId("stub-care-ledger")).toBeInTheDocument();
  expect(strip.scrollLeft).toBe(600 - (280 - 180 + 32));
});

test("choosing a tab already in view leaves the strip where it is", async () => {
  mount();
  await screen.findByText("Bella");
  const strip = screen.getByTestId("horse-tab-strip");
  strip.scrollLeft = 120;
  rects = { "horse-tab-strip": at(280, 1240), "tab-feed": at(600, 660) };
  fireEvent.click(screen.getByTestId("tab-feed"));
  expect(await screen.findByTestId("stub-feed")).toBeInTheDocument();
  expect(strip.scrollLeft).toBe(120);
});

// B12 review G: a Barn Owner counts as barn management in the active barn for ordinary owner updates, so they get the
// Updates tab, and only that one of the management tabs: Leasee access, Ledger access and Relationships stay with
// admin, barn managers and trainers. Other roles (a groom, a horse owner) get no Updates tab (controls).
test.each([
  ["barn_owner", [...BASE, "Identity", "Updates"]],
  ["groom", BASE],
  ["horse_owner", BASE],
])("B12 G: a %s's tabs", async (role, expected) => {
  mockUser = { id: "u-1", role, barn_id: "barn-a" };
  mount();
  await screen.findByText("Bella");
  expect(tabs().map((b) => b.textContent)).toEqual(expected);
});

test("B12 G: a barn owner's Updates tab opens the horse's owner updates", async () => {
  mockUser = { id: "u-1", role: "barn_owner", barn_id: "barn-a" };
  mount("/horses/h-1?tab=updates");
  expect(await screen.findByTestId("stub-updates")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-tab-unavailable")).not.toBeInTheDocument();
});

// Controls (they held before the change): the other management tabs stay closed to a barn owner, Updates to the rest.
test.each([
  ["barn_owner", "leasee"], ["barn_owner", "ledger"], ["barn_owner", "relationships"],
  ["groom", "updates"], ["horse_owner", "updates"],
])("B12 G: a %s's link to the %s tab says it isn't theirs and opens nothing of it", async (role, slug) => {
  mockUser = { id: "u-1", role, barn_id: "barn-a" };
  mount(`/horses/h-1?tab=${slug}`);
  expect(await screen.findByTestId("horse-tab-unavailable")).toBeInTheDocument();
  for (const stubbed of ["updates", "leasee", "ledger", "relationships"]) expect(screen.queryByTestId(`stub-${stubbed}`)).not.toBeInTheDocument();
});

// FF-09-R002: the preparation record sits under the feed schedule, told whose horse and who is reading (the panel
// itself shows nothing where the server has no preparations).
test("the Feed tab carries the preparation record for this horse and reader", async () => {
  mockUser = { id: "g-1", role: "groom", barn_id: "barn-a" };
  mount("/horses/h-1?tab=feed");
  await screen.findByText("Bella");
  expect(await screen.findByTestId("stub-feed")).toBeInTheDocument();
  expect(screen.getByTestId("stub-preparations")).toHaveTextContent("h-1:groom");
  fireEvent.click(screen.getByTestId("tab-overview"));
  expect(screen.queryByTestId("stub-preparations")).toBeNull();
});

test("a merged profile's Feed tab tells the panel, so nothing new is recorded on it", async () => {
  mockUser = { id: "g-1", role: "groom", barn_id: "barn-a" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? { ...HORSE, lifecycle_state: "merged" } : [] }));
  mount("/horses/h-1?tab=feed");
  await screen.findByText("Bella");
  expect(await screen.findByTestId("stub-preparations")).toHaveTextContent("h-1:groom:merged");
});
