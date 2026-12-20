import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import AppShell from "./AppShell";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn-a", set: jest.fn() },
  // Explicit confirmed synthetic authority for this existing role/navigation fixture.
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
let width, media, auth;
function setWidth(next) { act(() => { width = next; media.forEach((entry) => { entry.matches = entry.media.startsWith("(min-width") ? width >= 1024 : width <= 1023; entry.listeners.forEach((fn) => fn(entry)); }); }); }
function Location() { const location = useLocation(); const navigate = useNavigate(); return <><output data-testid="location">{location.pathname}</output><button onClick={() => navigate("/support")}>External navigation</button><button onClick={() => navigate(-1)}>Browser Back</button><button onClick={() => navigate(1)}>Browser Forward</button></>; }
function show(path = "/horses") { return render(<MemoryRouter initialEntries={[path]}><AppShell /><Location /></MemoryRouter>); }
async function open() { const interaction = userEvent.setup(); await interaction.click(screen.getByRole("button", { name: "Open menu" })); return interaction; }
function swipe(from, to) { fireEvent.touchStart(document, { touches: [{ clientX: from, clientY: 100 }], changedTouches: [{ clientX: from, clientY: 100 }] }); fireEvent.touchMove(document, { touches: [{ clientX: to, clientY: 103 }], changedTouches: [{ clientX: to, clientY: 103 }] }); fireEvent.touchEnd(document); }
beforeAll(() => { window.PointerEvent = MouseEvent; HTMLElement.prototype.hasPointerCapture = () => false; HTMLElement.prototype.setPointerCapture = () => {}; HTMLElement.prototype.releasePointerCapture = () => {}; HTMLElement.prototype.scrollIntoView = () => {}; });
beforeEach(() => {
  jest.clearAllMocks(); width = 390; media = [];
  window.matchMedia = jest.fn((query) => { const entry = { media: query, matches: query.startsWith("(min-width") ? width >= 1024 : width <= 1023, listeners: new Set() }; entry.addEventListener = (_, fn) => entry.listeners.add(fn); entry.removeEventListener = (_, fn) => entry.listeners.delete(fn); media.push(entry); return entry; });
  auth = { loading: false, user: { id: "owner", full_name: "Synthetic Owner", role: "horse_owner", barn_id: "barn-a", barn_name: "Synthetic barn", onboarding_completed: true }, logout: jest.fn(), refreshMe: jest.fn() };
  useAuth.mockImplementation(() => auth); api.get.mockResolvedValue({ data: [] });
});
test("closed mobile navigation is inaccessible and its 44 px trigger reports controlled state", () => {
  show(); const trigger = screen.getByRole("button", { name: "Open menu" });
  expect(trigger).toHaveAttribute("aria-expanded", "false"); expect(trigger).toHaveClass("size-11");
  expect(screen.queryByTestId("sidebar")).not.toBeInTheDocument(); expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});
test("opening exposes a named modal, one sidebar, and 44 px Close menu control", async () => {
  show(); await open(); const dialog = screen.getByRole("dialog", { name: "Navigation" });
  expect(screen.getByTestId("mobile-menu-btn")).toHaveAttribute("aria-expanded", "true"); expect(screen.getByTestId("mobile-menu-btn").getAttribute("aria-controls")).toBe(dialog.id);
  expect(within(dialog).getByRole("button", { name: "Close menu" })).toHaveClass("size-11"); expect(within(dialog).getByRole("navigation")).toBeInTheDocument();
  expect(screen.getAllByTestId("sidebar")).toHaveLength(1); expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
});
test("keyboard opening moves focus inside, traps Tab, and Escape restores trigger", async () => {
  show(); const interaction = userEvent.setup(); const trigger = screen.getByRole("button", { name: "Open menu" }); act(() => trigger.focus()); await interaction.keyboard("{Enter}");
  const dialog = screen.getByRole("dialog", { name: "Navigation" }); await waitFor(() => expect(dialog).toContainElement(document.activeElement));
  const close = within(dialog).getByRole("button", { name: "Close menu" }); act(() => close.focus()); await interaction.tab({ shift: true }); expect(dialog).toContainElement(document.activeElement);
  await interaction.tab(); expect(close).toHaveFocus(); await interaction.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument()); expect(trigger).toHaveFocus(); expect(trigger).toHaveAttribute("aria-expanded", "false");
});
test("Close menu restores focus and leaves background controls usable", async () => {
  show(); const interaction = await open(); await interaction.click(screen.getByRole("button", { name: "Close menu" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument()); expect(screen.getByRole("button", { name: "Open menu" })).toHaveFocus(); expect(screen.getByRole("combobox")).toBeInTheDocument();
});
test("owner navigation preserves canonical current selection and closes on link activation", async () => {
  show("/my-bills"); const interaction = await open(); const dialog = screen.getByRole("dialog");
  expect(within(dialog).getAllByRole("link").filter((link) => link.getAttribute("aria-current") === "page")).toHaveLength(1);
  expect(within(dialog).queryByRole("link", { name: "Training Sessions", exact: true })).not.toBeInTheDocument();
  await interaction.click(within(dialog).getByRole("link", { name: "Billing", exact: true }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument()); expect(screen.getByTestId("location")).toHaveTextContent("/my-bills");
});
test("a location change outside sidebar callbacks closes the drawer", async () => {
  show(); await open(); expect(screen.getByRole("dialog")).toBeInTheDocument(); fireEvent.click(screen.getByText("External navigation"));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument()); expect(screen.getByTestId("location")).toHaveTextContent("/support");
});
test("edge swipe opens and closes mobile drawer while vertical/nonedge gestures do not", async () => {
  show(); swipe(100, 180); expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  fireEvent.touchStart(document, { touches: [{ clientX: 5, clientY: 100 }] }); fireEvent.touchMove(document, { touches: [{ clientX: 80, clientY: 180 }] }); expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  swipe(5, 80); expect(await screen.findByRole("dialog", { name: "Navigation" })).toBeInTheDocument(); swipe(200, 120); await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});
test("desktop crossover releases modal and does not reopen drawer when returning mobile", async () => {
  show(); await open(); setWidth(1024); await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(screen.getAllByTestId("sidebar")).toHaveLength(1); expect(screen.queryByRole("button", { name: "Open menu" })).not.toBeInTheDocument(); expect(screen.getByRole("combobox")).toBeInTheDocument(); expect(document.body.style.pointerEvents).not.toBe("none"); act(() => screen.getByRole("combobox").focus()); expect(screen.getByRole("combobox")).toHaveFocus();
  swipe(5, 80); expect(screen.queryByRole("dialog")).not.toBeInTheDocument(); setWidth(1023);
  expect(screen.getByRole("button", { name: "Open menu" })).toHaveAttribute("aria-expanded", "false"); expect(screen.queryByTestId("sidebar")).not.toBeInTheDocument();
});
test("nested profile menu Escape closes only the menu and returns focus inside drawer", async () => {
  show(); const interaction = await open(); const dialog = screen.getByRole("dialog"); const profile = within(dialog).getByRole("button", { name: "Open profile menu" });
  await interaction.click(profile); expect(screen.getByRole("menu")).toBeInTheDocument(); await interaction.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument()); expect(screen.getByRole("dialog")).toBeInTheDocument(); expect(profile).toHaveFocus();
  await interaction.keyboard("{Escape}"); await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});
test("desktop retains one static role-authorized sidebar and no mobile modal", () => {
  width = 1440; auth.user = { ...auth.user, role: "trainer" }; show("/training");
  expect(screen.getAllByTestId("sidebar")).toHaveLength(1); expect(screen.getByRole("link", { name: "Training Sessions", exact: true })).toHaveAttribute("aria-current", "page");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument(); expect(screen.queryByRole("button", { name: "Open menu" })).not.toBeInTheDocument();
});

test("outside overlay interaction dismisses the mobile modal", async () => {
  show(); const interaction = await open();
  const overlay = screen.getByRole("dialog").previousElementSibling;
  expect(overlay).toHaveAttribute("data-state", "open");
  await interaction.click(overlay);
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(screen.getByRole("button", { name: "Open menu" })).toHaveFocus();
});

test.each([390, 1440])("a named adult reaches estimate reviews from navigation at width %i", async viewWidth => {
  width = viewWidth;
  auth.user = { ...auth.user, role: "barn_owner" };
  api.get.mockImplementation(async path => ({
    data: path === "/event-estimate-designations/capabilities" ? { available: true } : [],
  }));
  show();
  if (width < 1024) await open();
  const link = await screen.findByRole("link", { name: "Estimate reviews" });
  expect(link).toHaveAttribute("href", "/estimate-reviews");
});

test.each([
  ["barn_manager", "/dashboard/manager", "Operations"],
  ["barn_owner", "/dashboard/facility", "Facility"],
])("the %s reaches Inventory through the bounded mobile bar and More", async (role, home, group) => {
  width = 320;
  auth.user = { ...auth.user, role };
  show(home);
  const interaction = userEvent.setup();
  const bar = screen.getByRole("navigation", { name: "Mobile navigation" });
  expect(within(bar).getAllByRole("link").length).toBeLessThanOrEqual(3);
  expect(within(bar).queryByRole("link", { name: "Inventory" })).not.toBeInTheDocument();
  const more = within(bar).getByRole("button", { name: "More" });
  act(() => more.focus());
  await interaction.keyboard("{Enter}");
  let drawer = await screen.findByRole("dialog", { name: "More" });
  expect(within(drawer).getByRole("button", { name: "Close menu" })).toHaveFocus();
  await interaction.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(more).toHaveFocus();

  await interaction.keyboard("{Enter}");
  drawer = await screen.findByRole("dialog", { name: "More" });
  const header = within(drawer).getByRole("button", { name: new RegExp(`^${group}`) });
  if (header.getAttribute("aria-expanded") === "false") await interaction.click(header);
  await interaction.click(within(drawer).getByRole("link", { name: "Inventory" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(screen.getByTestId("location")).toHaveTextContent("/inventory");
  expect(more).toHaveFocus();
  expect(more).toHaveAttribute("aria-current", "true");
  await interaction.keyboard("{Enter}");
  expect(within(await screen.findByRole("dialog", { name: "More" })).getByRole("link", { name: "Inventory" })).toHaveAttribute("aria-current", "page");
});

test.each([
  ["barn_manager", "/dashboard/manager", "Operations"],
  ["barn_owner", "/dashboard/facility", "Facility"],
])("desktop Back restores the %s sidebar origin after focus moved", async (role, home, group) => {
  width = 1440;
  auth.user = { ...auth.user, role };
  show(home);
  const interaction = userEvent.setup();
  const header = screen.getByRole("button", { name: new RegExp(`^${group}`) });
  if (header.getAttribute("aria-expanded") === "false") await interaction.click(header);
  await interaction.click(screen.getByRole("link", { name: "Inventory" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/inventory");
  await interaction.click(screen.getByRole("button", { name: "Browser Back" }));
  expect(screen.getByTestId("location")).toHaveTextContent(home);
  expect(screen.getByRole("link", { name: "Inventory" })).toHaveFocus();
});

test("the guardian Schedule shortcut and its overview alias share the current destination", () => {
  auth.user = { ...auth.user, role: "parent" };
  show("/my-lessons");
  const bar = screen.getByRole("navigation", { name: "Mobile navigation" });
  expect(within(bar).getByRole("link", { name: "Schedule" })).toHaveAttribute("aria-current", "page");
  expect(within(bar).getByRole("button", { name: "More" })).not.toHaveAttribute("aria-current");
});

test("More tracks an available drawer destination on direct entry and after a drawer click", async () => {
  auth.user = { ...auth.user, id: "maintenance-manager", role: "barn_manager" };
  api.get.mockImplementation(async path => ({
    data: path === "/facility-maintenance/capabilities" ? { enabled: true } : [],
  }));
  show("/maintenance");
  const interaction = userEvent.setup();
  const more = screen.getByRole("button", { name: "More" });
  await waitFor(() => expect(more).toHaveAttribute("aria-current", "true"));
  await interaction.click(screen.getByRole("button", { name: "External navigation" }));
  await interaction.click(more);
  const drawer = screen.getByRole("dialog", { name: "More" });
  const header = within(drawer).getByRole("button", { name: /^Operations/ });
  if (header.getAttribute("aria-expanded") === "false") await interaction.click(header);
  await interaction.click(within(drawer).getByRole("link", { name: "Maintenance" }));
  expect(await screen.findByRole("button", { name: "More" })).toHaveAttribute("aria-current", "true");
});

test("More has no current indication for an unknown or unavailable destination", async () => {
  auth.user = { ...auth.user, id: "no-maintenance", role: "barn_manager" };
  const first = show("/unregistered");
  expect(screen.getByRole("button", { name: "More" })).not.toHaveAttribute("aria-current");
  first.unmount();
  show("/maintenance");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/facility-maintenance/capabilities"));
  expect(screen.getByRole("button", { name: "More" })).not.toHaveAttribute("aria-current");
});

test("desktop Back follows successive sidebar trips and ignores unrelated trips", async () => {
  width = 1440;
  auth.user = { ...auth.user, id: "estimate-owner", role: "barn_owner" };
  api.get.mockImplementation(async path => ({
    data: path === "/event-estimate-designations/capabilities" ? { available: true } : [],
  }));
  show("/dashboard/facility");
  const interaction = userEvent.setup();
  const inventory = screen.getByRole("link", { name: "Inventory" });
  const estimates = await screen.findByRole("link", { name: "Estimate reviews" });
  const back = screen.getByRole("button", { name: "Browser Back" });
  await interaction.click(inventory);
  await interaction.click(back);
  expect(inventory).toHaveFocus();
  await interaction.click(estimates);
  await interaction.click(back);
  expect(estimates).toHaveFocus();
  await interaction.click(screen.getByRole("button", { name: "External navigation" }));
  await interaction.click(back);
  expect(back).toHaveFocus();
});

test("the More drawer shares the Estimate reviews capability result with the bottom navigation", async () => {
  auth.user = { ...auth.user, id: "mobile-estimate-owner", role: "barn_owner" };
  const endpoint = "/event-estimate-designations/capabilities";
  api.get.mockImplementation(async path => ({ data: path === endpoint ? { available: true } : [] }));
  show("/estimate-reviews");
  const interaction = userEvent.setup();
  const more = screen.getByRole("button", { name: "More" });
  await waitFor(() => expect(more).toHaveAttribute("aria-current", "true"));
  await interaction.click(more);
  const drawer = screen.getByRole("dialog", { name: "More" });
  expect(within(drawer).getByRole("link", { name: "Estimate reviews" })).toHaveAttribute("aria-current", "page");
  expect(api.get.mock.calls.filter(([path]) => path === endpoint)).toHaveLength(1);
});

test("desktop Back restores the sidebar link after visiting the same destination history entry again", async () => {
  width = 1440;
  auth.user = { ...auth.user, role: "barn_owner" };
  show("/dashboard/facility");
  const interaction = userEvent.setup();
  const inventory = screen.getByRole("link", { name: "Inventory" });
  const back = screen.getByRole("button", { name: "Browser Back" });
  await interaction.click(inventory);
  await interaction.click(back);
  expect(inventory).toHaveFocus();
  await interaction.click(screen.getByRole("button", { name: "Browser Forward" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/inventory");
  await interaction.click(back);
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/facility");
  expect(inventory).toHaveFocus();
});
