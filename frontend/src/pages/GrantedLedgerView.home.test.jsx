// FF-07-R009 (acceptance FF-07-AC009): a grantor's preview of a ledger share has a home, the horse's page they open, so
// its title returns there and a preview opened by a deep link still has a way Back. A recipient may have no page for
// the horse at all, so they get no guessed link, only Back to where they came from. Pat, whose share ended or never
// was, sees nothing of it and gets a way home.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

let mockUser;
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import { api } from "../lib/api";
import GrantedLedgerView from "./GrantedLedgerView";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";

const VIEW = { horse_id: "h1", preview: true, share_state: "now", identity: { name: "Bella" }, generated_at: "2026-11-07",
  material_records_notice: "Information material to a buyer cannot be hidden.", redactions_applied: [], care_profile: {},
  health: { medications: [], vet_records: [], allergies: [] }, sections: {} };

function Where() { const { pathname, search } = useLocation(); return <output data-testid="where">{pathname}{search}</output>; }
const app = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <NavigationOriginTracker identity={`${mockUser.id}:${mockUser.role}`} />
    <Routes>
      <Route path="/horses/:id" element={<Link to="/horses/h1/ledger-view?grant_id=g1">Open the share</Link>} />
      <Route path="/horses/:horseId/ledger-view" element={<GrantedLedgerView />} />
    </Routes>
    <Where />
  </MemoryRouter>,
);

beforeEach(() => {
  resetNavigationOrigins();
  api.get.mockReset().mockResolvedValue({ data: VIEW });
});

test.each([
  ["horse_owner", "/owner/horses/h1"],
  ["rider", "/owner/horses/h1"],
  ["parent", "/owner/horses/h1"],
  ["barn_manager", "/horses/h1"],
  ["trainer", "/horses/h1"],
])("for a %s previewing a share, the title returns to the horse's page, and a deep link has Back to it", async (role, home) => {
  mockUser = { id: "u1", role };
  app("/horses/h1/ledger-view?grant_id=g1");
  const title = await screen.findByTestId("feature-home-title");
  expect(title).toHaveTextContent("Bella");
  expect(title).toHaveAttribute("href", home);
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", home);
  expect(screen.getByTestId("app-back")).toHaveAttribute("data-origin", "home");
});

test("opened from the horse's page, Back returns to that page", async () => {
  mockUser = { id: "m1", role: "barn_manager" };
  app("/horses/h1");
  fireEvent.click(screen.getByText("Open the share"));
  expect(await screen.findByTestId("feature-home-title")).toBeInTheDocument();
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/horses/h1");
  expect(screen.getByTestId("app-back")).toHaveAttribute("data-origin", "page");
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/horses/h1");
});

test("a recipient, who may have no page for this horse, gets the name as text and no guessed way back", async () => {
  mockUser = { id: "b1", role: "horse_owner" };   // a prospective buyer, an owner of other horses
  api.get.mockReset().mockResolvedValue({ data: { ...VIEW, preview: false } });
  app("/horses/h1/ledger-view?grant_id=g1");
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
  expect(screen.queryByTestId("feature-home-title")).toBeNull();
  expect(screen.queryByTestId("app-back")).toBeNull();
});

test("a recipient who opened the share from a page in the app gets Back to that page", async () => {
  mockUser = { id: "t9", role: "trainer" };
  api.get.mockReset().mockResolvedValue({ data: { ...VIEW, preview: false } });
  app("/horses/h1");
  fireEvent.click(screen.getByText("Open the share"));
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
  expect(screen.queryByTestId("feature-home-title")).toBeNull();
  expect(screen.getByTestId("app-back")).toHaveAttribute("data-origin", "page");
});

test("a provider, who has no horse page of their own, gets no guessed link even on a preview", async () => {
  mockUser = { id: "v1", role: "veterinarian" };
  app("/horses/h1/ledger-view?grant_id=g1");
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
  expect(screen.queryByTestId("feature-home-title")).toBeNull();
  expect(screen.queryByTestId("app-back")).toBeNull();
});

// FF-07-R009 (i): a provider's own pages had no feature home, so an origin there was dropped and Back did not render.
// Horse records (ProviderHorses) links to each share ("Open Ledger View"). Recommendations has no share link today; its
// case pins the same home entry, which every page opened from Recommendations relies on.
test.each(["/service-provider/horses", "/service-provider/recommendations"])(
  "an origin at %s is kept: a page opened from there gets Back to it", async (from) => {
    mockUser = { id: "v1", role: "veterinarian" };
    api.get.mockReset().mockResolvedValue({ data: { ...VIEW, preview: false } });
    render(
      <MemoryRouter initialEntries={[from]}>
        <NavigationOriginTracker identity="v1:veterinarian" />
        <Routes>
          <Route path={from} element={<Link to="/horses/h1/ledger-view?grant_id=g1">Open Ledger View</Link>} />
          <Route path="/horses/:horseId/ledger-view" element={<GrantedLedgerView />} />
        </Routes>
        <Where />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByText("Open Ledger View"));
    expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
    const back = screen.getByTestId("app-back");
    expect(back).toHaveAttribute("href", from);
    expect(back).toHaveAttribute("data-origin", "page");
    fireEvent.click(back);
    expect(screen.getByTestId("where")).toHaveTextContent(from);
  });

test("Pat, whose share ended or never was, sees nothing of the horse and gets a way home", async () => {
  mockUser = { id: "pat", role: "horse_owner" };
  api.get.mockReset().mockRejectedValue({ response: { status: 403 } });
  app("/horses/h1/ledger-view?grant_id=g1");
  expect(await screen.findByTestId("ledger-view-unavailable")).toBeInTheDocument();
  expect(screen.getByTestId("unavailable-home")).toBeInTheDocument();
  expect(screen.queryByText("Bella")).toBeNull();
  expect(screen.queryByTestId("feature-home-title")).toBeNull();
  expect(screen.queryByTestId("app-back")).toBeNull();   // no guess at a horse page Pat can't open either
});

test("after a preview, a share that is refused gets no way back to that preview's horse page", async () => {
  mockUser = { id: "o1", role: "horse_owner" };
  api.get.mockReset().mockImplementation((url, config) => (config?.params?.grant_id === "g2"
    ? Promise.reject({ response: { status: 403 } }) : Promise.resolve({ data: VIEW })));
  render(
    <MemoryRouter initialEntries={["/horses/h1/ledger-view?grant_id=g1"]}>
      <NavigationOriginTracker identity="o1:horse_owner" />
      <Routes><Route path="/horses/:horseId/ledger-view" element={<GrantedLedgerView />} /></Routes>
      <Link to="/horses/h1/ledger-view?grant_id=g2">Another share</Link>
    </MemoryRouter>,
  );
  expect(await screen.findByTestId("feature-home-title")).toHaveAttribute("href", "/owner/horses/h1");
  fireEvent.click(screen.getByText("Another share"));
  expect(await screen.findByTestId("ledger-view-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).toBeNull();
});
