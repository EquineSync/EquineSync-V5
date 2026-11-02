import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Sidebar from "./Sidebar";
import { api } from "../lib/api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(() => Promise.resolve({ data: [] })) } }));
jest.mock("./ProfileMenu", () => () => <button>Profile</button>);
jest.mock("./Logo", () => ({ Logo: () => <span>EquineSync</span> }));
beforeEach(() => api.get.mockResolvedValue({ data: [] }));

test.each([
  ["horse_owner", "/my-horses", "My Horses"],
  ["horse_owner", "/my-horses/care", "Daily Care"],
  ["rider", "/my-lessons", "Schedule"],
  ["parent", "/my-lessons", "Rider Overview"],
  ["groom", "/today", "Horse Checks"],
  ["barn_manager", "/billing/responsibilities", "Billing responsibilities"],
])("%s has one current sidebar entry at %s", (role, path, label) => {
  mockActor = { id: "synthetic", role, barn_id: "barn", billing_capabilities: { manage_responsibilities: true } };
  render(<MemoryRouter initialEntries={[path]}><Sidebar /></MemoryRouter>);
  const current = screen.getAllByRole("link").filter(link => link.getAttribute("aria-current") === "page");
  expect(current).toHaveLength(1);
  expect(current[0]).toHaveTextContent(label);
  expect(current[0]).toHaveAttribute("href", path);
  expect(document.querySelectorAll(".nav-active-rail")).toHaveLength(1);
});

test.each([
  ["/my-horses", "My Horses"],
  ["/my-horses/care", "Daily Care"],
])("an individual horse owner has one current entry at %s", (path, label) => {
  mockActor = { id: "synthetic-private-owner", role: "horse_owner", workspace: "private", plan_code: "individual_owner" };
  render(<MemoryRouter initialEntries={[path]}><Sidebar /></MemoryRouter>);
  const current = screen.getAllByRole("link").filter(link => link.getAttribute("aria-current") === "page");
  expect(current).toHaveLength(1);
  expect(current[0]).toHaveTextContent(label);
  expect(current[0]).toHaveAttribute("href", path);
  expect(document.querySelectorAll(".nav-active-rail")).toHaveLength(1);
});

test("a path with a matching text prefix is not a current route", () => {
  mockActor = { id: "synthetic", role: "barn_manager", barn_id: "barn" };
  render(<MemoryRouter initialEntries={["/billing-history-unrelated"]}><Sidebar /></MemoryRouter>);
  // Every link, including those in closed sections (expandable headers, 1 Nov 2026).
  expect(screen.getAllByRole("link", { hidden: true }).filter(link => link.getAttribute("aria-current") === "page")).toHaveLength(0);
});

test.each([
  ['training','Training Notes'],['health','Health'],['requests','Requests'],
])('the owner %s detail keeps exactly its own sidebar label active', (purpose,label)=>{
 mockActor={id:'owner-purpose',role:'horse_owner',barn_id:'barn'};
 render(<MemoryRouter initialEntries={[`/my-horses/${purpose}/horse`]}><Sidebar/></MemoryRouter>);
 const current=screen.getAllByRole('link').filter(link=>link.getAttribute('aria-current')==='page');
 expect(current).toHaveLength(1);expect(current[0]).toHaveTextContent(label);expect(current[0]).toHaveAttribute('href',`/my-horses/${purpose}`);
});
test.each([
  ['training','Training Notes'],['health','Health'],['requests','Requests'],
])('the individual owner %s home has exactly its own active sidebar label',(purpose,label)=>{
 mockActor={id:'individual-purpose',role:'horse_owner',workspace:'private',plan_code:'individual_owner'};
 render(<MemoryRouter initialEntries={[`/my-horses/${purpose}`]}><Sidebar/></MemoryRouter>);
 const current=screen.getAllByRole('link').filter(link=>link.getAttribute('aria-current')==='page');
 expect(current).toHaveLength(1);expect(current[0]).toHaveTextContent(label);
});
