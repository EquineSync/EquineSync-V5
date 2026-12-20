// FF-07-R009 (e): the Permission needed page is shown in place of a page this person's role can't open, at that page's
// own address. Its feature home is the refused feature, so neither Back nor the title may point there: Back returns only
// to the page the person came from, the title is plain text, and "Go to your home" is the way out.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import Forbidden from "./Forbidden";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { resolvePostLoginPath } from "../lib/roleLanding";

function Where() { const { pathname } = useLocation(); return <output data-testid="where">{pathname}</output>; }
const app = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <NavigationOriginTracker identity={`${mockUser.id}:${mockUser.role}`} />
    <Routes>
      <Route path="/today" element={<Link to="/horses/h1">Open the horse</Link>} />
      {/* App.js: RoleProtected renders <Forbidden /> in place, so the address stays the refused page's. */}
      <Route path="/horses/:id" element={<Forbidden />} />
    </Routes>
    <Where />
  </MemoryRouter>,
);

beforeEach(() => {
  resetNavigationOrigins();
  mockUser = { id: "r1", role: "rider", barn_id: "barn-1" };
});

test("opened by a link from outside, it offers no Back and no title link to the refused feature, only home", () => {
  app("/horses/h1");
  expect(screen.getByRole("heading", { name: "Permission needed" })).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).toBeNull();
  expect(screen.queryByTestId("feature-home-title")).toBeNull();
  expect(screen.getByTestId("forbidden-home")).toHaveAttribute("href", resolvePostLoginPath(mockUser));
  expect(resolvePostLoginPath(mockUser)).not.toBe("/horses");
});

test("opened from a page the person can open, Back returns there and the title still links nowhere", () => {
  app("/today");
  fireEvent.click(screen.getByText("Open the horse"));
  expect(screen.getByTestId("where")).toHaveTextContent("/horses/h1");
  expect(screen.getByRole("heading", { name: "Permission needed" })).toBeInTheDocument();
  expect(screen.queryByTestId("feature-home-title")).toBeNull();
  const back = screen.getByTestId("app-back");
  expect(back).toHaveAttribute("href", "/today");
  expect(back).toHaveAttribute("data-origin", "page");
  fireEvent.click(back);
  expect(screen.getByTestId("where")).toHaveTextContent("/today");
});
