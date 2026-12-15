// Expandable section headers (founder, 1 Nov 2026): a header shows its options
// beneath it; the current page's section is always open; open headers are
// remembered per person and barn on this device; nothing is added to or
// removed from any role's menu.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Sidebar, { NAV_START_OPEN, NAV_ONE_AT_A_TIME, NAV_SUBMENU_TONE, navStorageKey, toggleSection } from "./Sidebar";
import { getRoleNavigation } from "../lib/roleNavigation";
import { resetServiceRequestCapabilities } from "../lib/serviceRequestCapabilities";
import { api } from "../lib/api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(() => Promise.resolve({ data: [] })) } }));
jest.mock("./ProfileMenu", () => () => <button>Profile</button>);
jest.mock("./Logo", () => ({ Logo: () => <span>EquineSync</span> }));

beforeEach(() => { api.get.mockReset(); api.get.mockResolvedValue({ data: [] }); resetServiceRequestCapabilities(); window.localStorage.clear(); });

const ACTORS = {
  admin: { role: "admin" }, barn_owner: { role: "barn_owner" }, barn_manager: { role: "barn_manager" },
  trainer: { role: "trainer" }, groom: { role: "groom" }, working_student: { role: "working_student" },
  horse_owner: { role: "horse_owner" }, rider: { role: "rider" }, parent: { role: "parent" },
  service_provider: { role: "service_provider" }, veterinarian: { role: "veterinarian" }, farrier: { role: "farrier" },
  minor_rider: { role: "rider", minor_status: "minor_13_to_17" },
  individual_owner: { role: "horse_owner", workspace: "private", plan_code: "individual_owner" },
  billing_manager: { role: "barn_manager", billing_capabilities: { manage_responsibilities: true, manage_invoices: true } },
};
const actor = (name) => ({ id: `synthetic-${name}`, barn_id: "barn", ...ACTORS[name] });
const draw = (path = "/somewhere-unlisted", props = {}) =>
  render(<MemoryRouter initialEntries={[path]}><Sidebar {...props} /></MemoryRouter>);
const hrefs = (links) => links.map((link) => link.getAttribute("href")).sort();
const sectionHeader = (label) => screen.getByRole("button", { name: new RegExp(`^${label}`) });

test("the founder's three choices start at the recommended defaults", () => {
  expect([NAV_START_OPEN, NAV_ONE_AT_A_TIME, NAV_SUBMENU_TONE]).toEqual(["current", false, "ice"]);
});

test.each(Object.keys(ACTORS))("%s keeps exactly its menu: every link is there, and all show once the headers are open", async (name) => {
  mockActor = actor(name);
  const errors = jest.spyOn(console, "error");
  draw();
  // Sections may hold two entries for one destination: every row still has its own key.
  expect(errors.mock.calls.filter(([message]) => String(message).includes("same key"))).toEqual([]);
  errors.mockRestore();
  const sections = getRoleNavigation(mockActor);
  const expected = sections.flatMap((section) => section.items.map((item) => item.to)).sort();
  expect(hrefs(screen.getAllByRole("link", { hidden: true }))).toEqual(expected);
  for (const header of screen.queryAllByRole("button", { expanded: false })) await userEvent.click(header);
  expect(hrefs(screen.getAllByRole("link"))).toEqual(expected);
  // Each header names its section and controls the panel holding exactly its links.
  for (const section of sections) {
    const panel = document.getElementById(sectionHeader(section.label).getAttribute("aria-controls"));
    expect(hrefs(within(panel).getAllByRole("link"))).toEqual(section.items.map((item) => item.to).sort());
  }
});

// FF-46-R003/R004: Service openings is in four menus, and only where the server says it is switched on.
const OPENINGS = "/operations/service-openings";
const OPENINGS_SWITCH = "/service-openings/capabilities";
const openingsAsked = () => api.get.mock.calls.filter(([url]) => url === OPENINGS_SWITCH).length;
const answerOpenings = (answer) => api.get.mockImplementation((url) => (url === OPENINGS_SWITCH ? answer() : Promise.resolve({ data: [] })));
const settled = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const MENUS_WITH_OPENINGS = ["admin", "barn_manager", "trainer", "barn_owner"];

test.each(MENUS_WITH_OPENINGS.flatMap((name) => [
  [name, "switched off", () => Promise.resolve({ data: { available: false } })],
  [name, "not there", () => Promise.reject({ response: { status: 404 } })],
  [name, "not answering", () => Promise.reject(new Error("offline"))],
]))("%s is not offered Service openings while the switch is %s", async (name, _state, answer) => {
  mockActor = actor(name);
  answerOpenings(answer);
  draw();
  await waitFor(() => expect(openingsAsked()).toBe(1));
  await settled();
  for (const header of screen.queryAllByRole("button", { expanded: false })) await userEvent.click(header);
  expect(screen.getAllByRole("link").length).toBeGreaterThan(5);
  expect(screen.queryByRole("link", { name: "Service openings" })).not.toBeInTheDocument();
  expect(hrefs(screen.getAllByRole("link", { hidden: true }))).not.toContain(OPENINGS);
  // The search box reads this list as it stands (AppShell.jsx), so the item may not be in it.
  expect(getRoleNavigation(mockActor).flatMap((section) => section.items.map((item) => item.to))).not.toContain(OPENINGS);
});

test.each([["admin", "Inventory"], ["barn_manager", "Inventory"], ["trainer", "Facility"], ["barn_owner", "Inventory"]])(
  "with the switch on, %s is offered Service openings once, after %s", async (name, before) => {
    mockActor = actor(name);
    answerOpenings(() => Promise.resolve({ data: { available: true } }));
    draw();
    await waitFor(() => expect(hrefs(screen.getAllByRole("link", { hidden: true }))).toContain(OPENINGS));
    for (const header of screen.queryAllByRole("button", { expanded: false })) await userEvent.click(header);
    const names = screen.getAllByRole("link").map((link) => link.textContent.trim());
    expect(names.filter((label) => label === "Service openings")).toHaveLength(1);
    expect(names[names.indexOf("Service openings") - 1]).toBe(before);
  });

test("two menus on one page ask about Service openings once between them, and a read that failed is asked again", async () => {
  mockActor = actor("barn_manager");
  let answer = () => Promise.reject(new Error("offline"));
  answerOpenings(() => answer());
  const first = draw();
  await waitFor(() => expect(openingsAsked()).toBe(1));
  await settled();
  first.unmount();
  answer = () => Promise.resolve({ data: { available: true } });
  draw();
  draw();
  await waitFor(() => expect(hrefs(screen.getAllByRole("link", { hidden: true })).filter((to) => to === OPENINGS)).toHaveLength(2));
  expect(openingsAsked()).toBe(2);
});

test.each(["groom", "horse_owner", "rider", "parent", "veterinarian"])(
  "with the switch on, %s is not offered Service openings, and it is not asked about", async (name) => {
    mockActor = actor(name);
    answerOpenings(() => Promise.resolve({ data: { available: true } }));
    draw();
    await settled();
    expect(openingsAsked()).toBe(0);
    expect(hrefs(screen.getAllByRole("link", { hidden: true }))).not.toContain(OPENINGS);
  });

test("a header shows and hides its options together with aria-expanded", async () => {
  mockActor = actor("barn_manager");
  draw();
  const header = sectionHeader("Operations");
  const panel = document.getElementById(header.getAttribute("aria-controls"));
  expect(header).toHaveAttribute("aria-expanded", "false");
  expect(panel).not.toBeVisible();
  await userEvent.click(header);
  expect(header).toHaveAttribute("aria-expanded", "true");
  expect(panel).toBeVisible();
  expect(panel).toHaveClass("bg-equine-ice");
  await userEvent.click(header);
  expect(header).toHaveAttribute("aria-expanded", "false");
  expect(panel).not.toBeVisible();
});

test("the current page's section is open, says so, and stays open", async () => {
  mockActor = actor("billing_manager");
  draw("/billing/responsibilities");
  const current = screen.getByRole("link", { current: "page" });
  const panel = current.closest("ul");
  const header = screen.getAllByRole("button", { expanded: true }).find((b) => b.getAttribute("aria-controls") === panel.id);
  expect(header).toHaveTextContent("(current section)");
  await userEvent.click(header);
  expect(header).toHaveAttribute("aria-expanded", "true");
  expect(current).toBeVisible();
  expect(current).toHaveClass("nav-active-rail", "nav-active-rail-on-submenu");
});

test("open headers are remembered for this person in this barn; another barn starts fresh", async () => {
  mockActor = actor("barn_manager");
  const first = draw();
  await userEvent.click(sectionHeader("Operations"));
  first.unmount();
  const second = draw();
  expect(sectionHeader("Operations")).toHaveAttribute("aria-expanded", "true");
  expect(JSON.parse(window.localStorage.getItem(navStorageKey(mockActor)))).toEqual(["Operations"]);
  second.unmount();
  mockActor = { ...actor("barn_manager"), barn_id: "second-barn" };
  draw();
  expect(sectionHeader("Operations")).toHaveAttribute("aria-expanded", "false");
});

test("storage that cannot be used falls back to the default without breaking the menu", async () => {
  mockActor = actor("barn_manager");
  const get = jest.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
  const set = jest.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
  try {
    draw();
    const header = sectionHeader("Operations");
    expect(header).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "true");
  } finally { get.mockRestore(); set.mockRestore(); }
});

test("Escape inside open options closes them and returns focus to the header", async () => {
  mockActor = actor("barn_manager");
  draw();
  const header = sectionHeader("Operations");
  await userEvent.click(header);
  const panel = document.getElementById(header.getAttribute("aria-controls"));
  within(panel).getAllByRole("link")[0].focus();
  await userEvent.keyboard("{Escape}");
  expect(header).toHaveAttribute("aria-expanded", "false");
  expect(header).toHaveFocus();
});

test("inside the mobile drawer, Escape is left to the drawer and the section stays open", async () => {
  mockActor = actor("barn_manager");
  render(<MemoryRouter initialEntries={["/somewhere-unlisted"]}><div role="dialog"><Sidebar /></div></MemoryRouter>);
  const header = sectionHeader("Operations");
  await userEvent.click(header);
  within(document.getElementById(header.getAttribute("aria-controls"))).getAllByRole("link")[0].focus();
  await userEvent.keyboard("{Escape}");
  expect(header).toHaveAttribute("aria-expanded", "true");
  expect(JSON.parse(window.localStorage.getItem(navStorageKey(mockActor)))).toEqual(["Operations"]);
});

test("following a link still closes the mobile drawer", async () => {
  mockActor = actor("barn_manager");
  const onNavigate = jest.fn();
  draw("/somewhere-unlisted", { onNavigate });
  await userEvent.click(sectionHeader("Operations"));
  await act(async () => { await userEvent.click(screen.getByTestId("nav-messages")); });
  expect(onNavigate).toHaveBeenCalled();
});

test("one at a time closes the others when set; the current section never closes", () => {
  expect(toggleSection(["A"], "B", { oneAtATime: false })).toEqual(["A", "B"]);
  expect(toggleSection(["A"], "B", { oneAtATime: true })).toEqual(["B"]);
  expect(toggleSection(["A", "B"], "A", { oneAtATime: false })).toEqual(["B"]);
  const open = ["B"];
  expect(toggleSection(open, "C", { current: "C" })).toBe(open);
});

test("a rider who owns a horse has My Horses in the menu, and one who doesn't, doesn't", async () => {
  const { api } = jest.requireMock("../lib/api");
  const { resetRiderOwnsHorse } = jest.requireActual("../lib/riderHorsesCapability");
  mockActor = actor("rider");
  resetRiderOwnsHorse();
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/owner/horses" ? { items: [{ id: "a", owned: true }] } : [] }));
  const { unmount } = draw("/my-lessons");   // the Rider section is open on one of its own pages
  await waitFor(() => expect(screen.getAllByRole("link").map((l) => l.getAttribute("href"))).toContain("/my-horses"));
  unmount();
  mockActor = { ...actor("rider"), id: "synthetic-rider-2" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/owner/horses" ? { items: [{ id: "b" }] } : [] }));
  draw("/my-lessons");
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(api.get).toHaveBeenCalledWith("/owner/horses");
  expect(screen.getAllByRole("link").map((l) => l.getAttribute("href"))).not.toContain("/my-horses");
});
