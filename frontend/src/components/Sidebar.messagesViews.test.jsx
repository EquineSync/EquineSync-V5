// FF-28-R001 PR 1 (COMMS_FEATURES=messages_navigation): with the switch on, the side menu's one Messages item becomes
// "All messages" and "Message drafts". With it off (the server's 404), or for anyone the server doesn't offer views,
// the menu keeps its one Messages item.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Sidebar from "./Sidebar";
import { messageViews, messageViewsKey, resetMessageViews } from "../lib/messageViews";
import { api } from "../lib/api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("./ProfileMenu", () => () => <button>Profile</button>);
jest.mock("./Logo", () => ({ Logo: () => <span>EquineSync</span> }));

const VIEWS = "/messages/views";
const ON = () => Promise.resolve({ data: { views: ["all", "drafts"] } });
const OFF = () => Promise.reject({ response: { status: 404 } });
function serve(answer) {
  api.get.mockImplementation((url) => (url === VIEWS ? answer() : Promise.resolve({ data: [] })));
}
const draw = (at = "/somewhere-unlisted") => render(<MemoryRouter initialEntries={[at]}><Sidebar /></MemoryRouter>);
const openMenu = () => document.querySelectorAll('button[aria-controls^="nav-section-"][aria-expanded="false"]')
  .forEach((button) => fireEvent.click(button));
const asked = () => api.get.mock.calls.filter(([url]) => url === VIEWS).length;
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const links = (href) => screen.queryAllByRole("link").filter((link) => link.getAttribute("href") === href);

beforeEach(() => { jest.clearAllMocks(); resetMessageViews(); window.localStorage.clear(); });

test.each(["barn_manager", "admin", "barn_owner", "groom", "working_student", "trainer", "horse_owner", "rider", "parent"])(
  "with the switch on, a %s's menu offers All messages and Message drafts in place of Messages", async (role) => {
    mockActor = { id: `synthetic-${role}`, role, barn_id: "barn" };
    serve(ON);
    draw();
    openMenu();
    const all = await screen.findByRole("link", { name: "All messages" });
    expect(all).toHaveAttribute("href", "/messaging");
    expect(screen.getByRole("link", { name: "Message drafts" })).toHaveAttribute("href", "/messaging/drafts");
    expect(screen.queryByRole("link", { name: "Messages" })).not.toBeInTheDocument();
    // Unread waits for the opened record (opened_state): not offered here, so not shown.
    expect(screen.queryByRole("link", { name: "Unread messages" })).not.toBeInTheDocument();
    expect(links("/messaging")).toHaveLength(1);
    expect(links("/messaging/drafts")).toHaveLength(1);
  });

test.each(["barn_manager", "horse_owner"])("with Unread offered too, a %s's menu has All, Unread and Drafts, in that order",
  async (role) => {
    mockActor = { id: `synthetic-${role}`, role, barn_id: "barn" };
    serve(() => Promise.resolve({ data: { views: ["all", "unread", "drafts"] } }));
    draw();
    openMenu();
    const unread = await screen.findByRole("link", { name: "Unread messages" });
    expect(unread).toHaveAttribute("href", "/messaging/unread");
    const order = screen.getAllByRole("link").map((link) => link.textContent.trim())
      .filter((name) => ["All messages", "Unread messages", "Message drafts"].includes(name));
    expect(order).toEqual(["All messages", "Unread messages", "Message drafts"]);
  });

test("with the switch off the menu keeps Messages, and a remount does not ask again", async () => {
  mockActor = { id: "synthetic-mgr", role: "barn_manager", barn_id: "barn" };
  serve(OFF);
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  first.unmount();
  draw();
  openMenu();
  await settle();
  expect(screen.getByRole("link", { name: "Messages" })).toHaveAttribute("href", "/messaging");
  expect(screen.queryByRole("link", { name: "Message drafts" })).not.toBeInTheDocument();
  expect(asked()).toBe(1);
});

test("a failed ask keeps Messages, and the next page asks again", async () => {
  mockActor = { id: "synthetic-mgr", role: "barn_manager", barn_id: "barn" };
  serve(() => Promise.reject({ response: { status: 500 } }));
  const first = draw();
  openMenu();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  expect(screen.getByRole("link", { name: "Messages" })).toBeInTheDocument();
  first.unmount();
  serve(ON);
  draw();
  openMenu();
  expect(await screen.findByRole("link", { name: "Message drafts" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

test("after a failed ask, a check that succeeds elsewhere (the Drafts page's Retry) updates the menu in place", async () => {
  mockActor = { id: "synthetic-mgr", role: "barn_manager", barn_id: "barn" };
  serve(() => Promise.reject({ response: { status: 500 } }));
  draw();
  openMenu();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  expect(screen.getByRole("link", { name: "Messages" })).toBeInTheDocument();
  serve(ON);
  await act(async () => { await messageViews(messageViewsKey(mockActor, "barn")); });
  expect(await screen.findByRole("link", { name: "Message drafts" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

test("after a failed ask, the mounted menu asks again when the window is focused", async () => {
  mockActor = { id: "synthetic-mgr", role: "barn_manager", barn_id: "barn" };
  serve(() => Promise.reject({ response: { status: 500 } }));
  draw();
  openMenu();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  serve(ON);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(await screen.findByRole("link", { name: "Message drafts" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

// The paywall gate's 402 (core/paywall_gate: an unpaid self-serve barn's management) doesn't go away by itself, so it is
// remembered as none, as a 404 is (the lead, #1701 comment 7667143793): never asked again on focus or remount.
test("a 402 is remembered as no views: the menu keeps Messages, and neither a focus nor a remount asks again", async () => {
  mockActor = { id: "synthetic-mgr", role: "barn_manager", barn_id: "barn" };
  serve(() => Promise.reject({ response: { status: 402 } }));
  const first = draw();
  openMenu();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  expect(screen.getByRole("link", { name: "Messages" })).toHaveAttribute("href", "/messaging");
  serve(ON);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await settle();
  first.unmount();
  draw();
  openMenu();
  await settle();
  expect(screen.queryByRole("link", { name: "Message drafts" })).not.toBeInTheDocument();
  expect(asked()).toBe(1);
});

// What was remembered is cleared when the account is read again (AuthContext.refreshMe calls resetMessageViews; the
// lead, #1990 comment 7695930712), and a mounted menu asks again: a payment in this page load opens the paywall's 402,
// and an adult date of birth entered (RiderBirthdatePrompt) ends the inbox's 403 for a rider of unknown age.
test.each([[402, "paid in this page load"], [403, "an adult date of birth entered"]])(
  "a remembered %i is asked again once the account is read again (%s)", async (status) => {
    mockActor = { id: "synthetic-rider", role: "rider", barn_id: "barn" };
    serve(() => Promise.reject({ response: { status } }));
    draw();
    openMenu();
    await waitFor(() => expect(asked()).toBe(1));
    await settle();
    expect(screen.queryByRole("link", { name: "Message drafts" })).not.toBeInTheDocument();
    serve(ON);
    await act(async () => { resetMessageViews(); });
    expect(await screen.findByRole("link", { name: "Message drafts" })).toBeInTheDocument();
    expect(asked()).toBe(2);
  });

test("another account in the same page load is asked for afresh", async () => {
  mockActor = { id: "synthetic-mgr", role: "barn_manager", barn_id: "barn" };
  serve(OFF);
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  first.unmount();
  mockActor = { id: "synthetic-owner", role: "horse_owner", barn_id: "barn" };
  serve(ON);
  draw();
  openMenu();
  expect(await screen.findByRole("link", { name: "Message drafts" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

test.each(["service_provider", "veterinarian"])("a %s has no Messages item and is never asked", async (role) => {
  mockActor = { id: `synthetic-${role}`, role, barn_id: "barn" };
  serve(ON);
  draw();
  openMenu();
  await settle();
  expect(asked()).toBe(0);
  expect(screen.queryByRole("link", { name: "Message drafts" })).not.toBeInTheDocument();
});

test.each([["/messaging", "All messages"], ["/messaging?conversation=c1", "All messages"], ["/messaging/unread", "Unread messages"], ["/messaging/drafts", "Message drafts"]])(
  "at %s only %s is the current page", async (at, current) => {
    mockActor = { id: "synthetic-owner", role: "horse_owner", barn_id: "barn" };
    serve(() => Promise.resolve({ data: { views: ["all", "unread", "drafts"] } }));
    draw(at);
    openMenu();
    await screen.findByRole("link", { name: "Message drafts" });
    for (const name of ["All messages", "Unread messages", "Message drafts"]) {
      const link = screen.getByRole("link", { name });
      if (name === current) expect(link).toHaveAttribute("aria-current", "page");
      else expect(link).not.toHaveAttribute("aria-current");
    }
  });
