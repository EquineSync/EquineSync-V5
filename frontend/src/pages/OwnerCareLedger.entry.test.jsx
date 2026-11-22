// FF-06-R009 on the owner's horse page: a refusal and a failure say different things, both keep a way back to where
// the person came from, a link to a section lands on it, and Passport has a link only when there's a passport to show.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
jest.mock("../components/CuratedTimeline", () => () => <p>Timeline rows</p>);
import OwnerCareLedger from "./OwnerCareLedger";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

const SUMMARY = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [],
  visible_sections: { identity: { name: "Juniper", breed: "Warmblood" } }, recent_owner_requests: [], training_summary: {} };
const PASSPORT = { purpose: "owner_view", generated_at: "2026-11-01", notice: "n",
  fields: { name: { value: "Juniper", state: "known", source: "profile", as_of: null, disputed: false } } };
const refused = () => Promise.reject({ response: { status: 404 } });
let summary;
let passport;
const serve = () => api.get.mockImplementation((url) => {
  if (url.includes("/owner-summary")) return summary();
  if (url.includes("/passport")) return passport();
  return refused();   // every other panel hides itself on a refusal
});

function Where() { const { pathname, search, hash } = useLocation(); return <output data-testid="where">{pathname}{search}{hash}</output>; }
function Portal() { return <Link to="/owner/horses/Juniper">Open Juniper</Link>; }
const app = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <NavigationOriginTracker identity="alex:horse_owner" />
    <Routes>
      <Route path="/owner-portal" element={<Portal />} />
      <Route path="/my-horses" element={<Portal />} />
      <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
    </Routes>
    <Where />
  </MemoryRouter>,
);

let scrolledTo;
beforeEach(() => {
  jest.clearAllMocks();
  resetNavigationOrigins();
  mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
  summary = () => Promise.resolve({ data: SUMMARY });
  passport = refused;
  scrolledTo = [];
  Element.prototype.scrollIntoView = function scroll() { scrolledTo.push(this.id); };
  serve();
});

test("a refused horse says it is unavailable, shows nothing of it, and offers Back to where the person came from", async () => {
  summary = refused;
  app("/owner-portal");
  fireEvent.click(screen.getByText("Open Juniper"));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Care is unavailable in this account or facility.");
  expect(screen.queryByTestId("owner-care-ledger")).not.toBeInTheDocument();
  expect(screen.queryByText("Juniper")).not.toBeInTheDocument();
  const back = screen.getByTestId("owner-care-error-back");
  expect(back).toHaveAttribute("href", "/owner-portal");
  fireEvent.click(back);
  expect(screen.getByTestId("where")).toHaveTextContent("/owner-portal");
});

test("a failed read keeps Back to the owner's own list with its filters", async () => {
  summary = () => Promise.reject({ response: { status: 503 } });
  app("/my-horses?view=care");
  fireEvent.click(screen.getByText("Open Juniper"));
  await screen.findByRole("alert");
  expect(screen.getByRole("link", { name: "Back to My Horses" })).toHaveAttribute("href", "/my-horses?view=care");
  expect(screen.queryByTestId("owner-care-error-back")).not.toBeInTheDocument();
});

test.each([
  ["a server error", () => Promise.reject({ response: { status: 503 } })],
  ["too many reads at once", () => Promise.reject({ response: { status: 429 } })],
  ["no answer", () => Promise.reject(Object.assign(new Error("Network Error"), { isAxiosError: true }))],
])("%s says care could not be loaded, not that it is unavailable, and Try again reads again", async (_name, failure) => {
  let calls = 0;
  summary = () => (++calls === 1 ? failure() : Promise.resolve({ data: SUMMARY }));
  app("/owner/horses/Juniper");
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("This horse's care could not be loaded.");
  expect(alert).not.toHaveTextContent("unavailable");
  expect(screen.getByRole("link", { name: "Back to My Horses" })).toHaveAttribute("href", "/my-horses");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Warmblood")).toBeInTheDocument();
});

test("a link to the care history lands on it once the page has loaded", async () => {
  app("/owner/horses/Juniper#care-history");
  await screen.findByText("Warmblood");
  await waitFor(() => expect(scrolledTo).toContain("care-history"));
});

test("Passport gets a link on the page only when there is a passport to show, and it lands there", async () => {
  passport = () => Promise.resolve({ data: PASSPORT });
  app("/owner/horses/Juniper");
  const link = await screen.findByTestId("owner-passport-link");
  expect(link).toHaveAttribute("href", "/owner/horses/Juniper#passport");
  fireEvent.click(link);
  expect(screen.getByTestId("where")).toHaveTextContent("/owner/horses/Juniper#passport");
  await waitFor(() => expect(scrolledTo).toContain("passport"));
});

test("with the passport read off or refused there is no Passport link to an empty place", async () => {
  app("/owner/horses/Juniper");
  await screen.findByText("Warmblood");
  await act(async () => { await Promise.resolve(); });
  expect(screen.queryByTestId("owner-passport-link")).not.toBeInTheDocument();
});

test("a deep link to the passport lands there once it is shown, and never on an empty place", async () => {
  passport = () => Promise.resolve({ data: PASSPORT });
  const shown = app("/owner/horses/Juniper#passport");
  await screen.findByTestId("horse-passport-view");
  await waitFor(() => expect(scrolledTo).toContain("passport"));
  shown.unmount();
  scrolledTo = [];
  passport = refused;
  app("/owner/horses/Juniper#passport");
  await screen.findByText("Warmblood");
  await act(async () => { await Promise.resolve(); });
  expect(scrolledTo).not.toContain("passport");
});

test("after a failed refresh a passport link waits for the new passport, not the one that was on screen", async () => {
  passport = () => Promise.resolve({ data: PASSPORT });
  app("/owner/horses/Juniper#passport");
  await screen.findByTestId("horse-passport-view");
  await waitFor(() => expect(scrolledTo).toContain("passport"));
  let again;
  summary = () => Promise.reject({ response: { status: 503 } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByRole("alert");
  scrolledTo = [];
  summary = () => Promise.resolve({ data: SUMMARY });
  passport = () => new Promise((resolve) => { again = resolve; });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("Warmblood");
  await act(async () => { await Promise.resolve(); });
  expect(scrolledTo).not.toContain("passport");   // the old passport is gone; the new one hasn't answered
  await act(async () => { again({ data: PASSPORT }); });
  await waitFor(() => expect(scrolledTo).toContain("passport"));
});
