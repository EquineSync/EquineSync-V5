// FF-09-R006: the Need help menu entry reaches barn staff from the menu they already use, and only where the
// server has Need help (its settings read answers, or refuses a non-lead with the lead-only words).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Sidebar from "./Sidebar";
import { LEAD_REFUSAL, resetCareHelpAvailable } from "../lib/careHelp";
import { api } from "../lib/api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("./ProfileMenu", () => () => <button>Profile</button>);
jest.mock("./Logo", () => ({ Logo: () => <span>EquineSync</span> }));

const SETTINGS = "/care-help/settings";
function serve(answer) {
  api.get.mockImplementation((url) => (url === SETTINGS ? answer() : Promise.resolve({ data: [] })));
}
const draw = () => render(<MemoryRouter initialEntries={["/somewhere-unlisted"]}><Sidebar /></MemoryRouter>);
const openMenu = () => document.querySelectorAll('button[aria-controls^="nav-section-"][aria-expanded="false"]')
  .forEach((button) => fireEvent.click(button));
const asked = () => api.get.mock.calls.filter(([url]) => url === SETTINGS).length;
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

beforeEach(() => { jest.clearAllMocks(); resetCareHelpAvailable(); window.localStorage.clear(); });

test.each([
  ["groom", () => Promise.reject({ response: { status: 403, data: { detail: LEAD_REFUSAL } } })],
  ["working_student", () => Promise.reject({ response: { status: 403, data: { detail: LEAD_REFUSAL } } })],
  ["trainer", () => Promise.resolve({ data: { need_help_enabled: false } })],
  ["barn_manager", () => Promise.resolve({ data: { need_help_enabled: true } })],
])("a %s sees Need help once, linking to the page", async (role, answer) => {
  mockActor = { id: `synthetic-${role}`, role, barn_id: "barn" };
  serve(answer);
  draw();
  openMenu();
  const entry = await screen.findByRole("link", { name: "Need help" });
  expect(entry).toHaveAttribute("href", "/care/help");
  expect(screen.getAllByRole("link").filter((link) => link.getAttribute("href") === "/care/help")).toHaveLength(1);
});

test("where the routes are not mounted there is no entry, and a remount does not ask again", async () => {
  mockActor = { id: "synthetic-groom", role: "groom", barn_id: "barn" };
  serve(() => Promise.reject({ response: { status: 404 } }));
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  first.unmount();
  draw();
  openMenu();
  await settle();
  expect(screen.queryByRole("link", { name: "Need help" })).not.toBeInTheDocument();
  expect(asked()).toBe(1);
});

test("a horse owner is never asked about Need help and has no entry", async () => {
  mockActor = { id: "synthetic-owner", role: "horse_owner", barn_id: "barn" };
  serve(() => Promise.resolve({ data: { need_help_enabled: true } }));
  draw();
  openMenu();
  await settle();
  expect(screen.queryByRole("link", { name: "Need help" })).not.toBeInTheDocument();
  expect(asked()).toBe(0);
});
