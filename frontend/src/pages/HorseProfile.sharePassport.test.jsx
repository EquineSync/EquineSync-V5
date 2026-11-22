// FF-07-R009 with the lead's L1 (22 Nov): the staff horse page offers Share Passport to someone who manages the horse,
// which opens the existing reviewed share in its Ledger access tab and lands on it. Pat, staff at another barn, follows
// the same link and gets no horse and a safe way home. The real BackLink and origin tracker are mounted.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
let mockLedgerProps = [];
let mockShareLate = false;   // the share opens only when mockOpenShare() is called (a slow read)
let mockOpenShare = null;
let mockShareFails = false;   // the first read fails; Try again reads it
// As the panel: the share opens once for a link (not again for one the page already opened), closes and opens again
// with its own button, and tells the page when there is something to land on.
jest.mock("../components/HorseLedgerAccessPanel", () => function Stub(props) {
  const React = require("react");
  mockLedgerProps.push(props);
  const { onShareTarget, startShare, shareOpened } = props;
  const [ready, setReady] = React.useState(!mockShareLate);
  const [failed, setFailed] = React.useState(mockShareFails);   // a first read that failed, until Try again
  const [opened, setOpened] = React.useState(false);
  mockOpenShare = () => setReady(true);
  React.useEffect(() => { if (startShare && ready && !failed && !shareOpened) setOpened(true); }, [startShare, ready, failed, shareOpened]);
  const open = Boolean(startShare) && opened;
  const kind = !startShare ? false : failed ? "failed" : open ? "share" : false;
  React.useEffect(() => { onShareTarget?.(kind); }, [kind, onShareTarget]);
  if (failed) return <p id={startShare ? "share-passport" : undefined} data-testid="stub-failed">Couldn&apos;t be loaded.
    <button type="button" onClick={() => setFailed(false)}>Try again</button></p>;
  return <>{open ? <form id="share-passport" data-testid="stub-share-form" /> : <div data-testid="stub-ledger" />}
    <button type="button" onClick={() => setOpened((now) => !now)}>Toggle share</button></>;
});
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

let scrolledTo;
beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockReset();
  mockLedgerProps = [];
  mockShareLate = false;
  mockShareFails = false;
  scrolledTo = [];
  Element.prototype.scrollIntoView = function scroll() { scrolledTo.push(this.id); };
});

test("someone who manages the horse is offered Share Passport, which opens the reviewed share and lands on it", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] }));
  app("/horses?q=bel", "mgr-1:barn_manager");
  fireEvent.click(screen.getByText("Bella"));
  const link = await screen.findByTestId("horse-share-passport-link");
  expect(link).toHaveTextContent("Share Passport");
  expect(link).toHaveAttribute("href", "/horses/h-1?tab=ledger#share-passport");
  fireEvent.click(link);
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  expect(mockLedgerProps.at(-1)).toEqual(expect.objectContaining({ startShare: expect.any(String), showUnavailable: true }));
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/horses?q=bel");
});

test("the Ledger access tab opened by itself doesn't open the share", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] }));
  app("/horses/h-1?tab=ledger", "mgr-1:barn_manager");
  expect(await screen.findByTestId("stub-ledger")).toBeInTheDocument();
  expect(mockLedgerProps.at(-1).startShare).toBeNull();
});

test.each(["groom", "trainer"])("a %s is offered no Share Passport on the staff page", async (role) => {
  // A trainer may share only a horse assigned to them, which the Ledger access tab's own button knows.
  mockUser = { id: "s1", role, barn_id: "barn-a" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] }));
  app("/horses/h-1", `s1:${role}`);
  await screen.findByTestId("horse-tab-strip");
  expect(screen.queryByTestId("horse-share-passport-link")).toBeNull();
});

test("Pat, staff at another barn, follows the Share Passport link and gets no horse, no share and a safe way home", async () => {
  mockUser = { id: "pat", role: "barn_manager", barn_id: "barn-b" };
  api.get.mockImplementation(() => Promise.reject(Object.assign(new Error("404"), { response: { status: 404 } })));
  app("/horses/h-1?tab=ledger#share-passport", "pat:barn_manager");
  expect(await screen.findByText("This horse isn't available to you")).toBeInTheDocument();
  expect(screen.getByTestId("unavailable-home")).toBeInTheDocument();
  expect(screen.queryByText("Bella")).not.toBeInTheDocument();
  expect(screen.queryByTestId("stub-share-form")).toBeNull();
  expect(mockLedgerProps).toEqual([]);
});

const manager = () => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horses/h-1" ? HORSE : [] }));
};

test("a share that opens only after the landing's hold is still landed on once it does", async () => {
  manager();
  mockShareLate = true;
  app("/horses/h-1?tab=ledger#share-passport", "mgr-1:barn_manager");
  await screen.findByTestId("stub-ledger");
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 3300)); });   // past the 3 s hold
  expect(scrolledTo).not.toContain("share-passport");
  act(() => mockOpenShare());
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
}, 10000);

test("following Share Passport again is a new request: a share closed since opens again and is landed on", async () => {
  manager();
  app("/horses/h-1", "mgr-1:barn_manager");
  fireEvent.click(await screen.findByTestId("horse-share-passport-link"));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  const first = mockLedgerProps.at(-1).startShare;
  fireEvent.click(screen.getByText("Toggle share"));   // Close
  expect(screen.queryByTestId("stub-share-form")).toBeNull();
  const landings = scrolledTo.length;
  fireEvent.click(screen.getByTestId("horse-share-passport-link"));
  await waitFor(() => expect(mockLedgerProps.at(-1).startShare).not.toBe(first));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo.length).toBeGreaterThan(landings));
});

test("once the link has landed, closing the share and opening it with the panel's own button doesn't move the page", async () => {
  manager();
  app("/horses/h-1?tab=ledger#share-passport", "mgr-1:barn_manager");
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 3300)); });   // the landing's hold is over
  const landings = scrolledTo.length;
  fireEvent.click(screen.getByText("Toggle share"));   // Close
  fireEvent.click(screen.getByText("Toggle share"));   // and the panel's own Share Passport
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 400)); });
  expect(scrolledTo.length).toBe(landings);
}, 10000);

test("a share link that lands on a failed read lands again on the share that Try again opens", async () => {
  manager();
  mockShareFails = true;
  app("/horses/h-1?tab=ledger#share-passport", "mgr-1:barn_manager");
  expect(await screen.findByTestId("stub-failed")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  const landings = scrolledTo.length;
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo.length).toBeGreaterThan(landings));
});
