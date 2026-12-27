// The shell puts the person's look on the page while it is on screen, and takes it off with it, so sign-in, the public
// site and the admin portal (none of which is inside the shell) never show one.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./Sidebar", () => function MockSidebar() { return <nav data-testid="menu-look">{jest.requireActual("../lib/looks").useLook({})}</nav>; });
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn() },
  activeBarn: { get: () => "barn-a" },
  sessionIdentity: { get: () => null, version: () => 1, credentialsCurrent: () => true },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
let mockSwipe;
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: (_, handlers) => { mockSwipe = handlers; return () => {}; } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

beforeEach(() => { sessionStorage.clear(); api.get.mockRejectedValue(new Error("offline")); });

const signIn = (app_look, more) => useAuth.mockReturnValue({ loading: false, user: {
  id: "actor", role: "barn_manager", full_name: "Synthetic actor", barn_id: "barn-a", app_look, ...more } });
let go;
const Go = () => { go = useNavigate(); return null; };
const shell = (at = "/dashboard/manager") => <MemoryRouter initialEntries={[at]}><AppShell /><Go /></MemoryRouter>;
const look = () => document.documentElement.getAttribute("data-look");

test("the look follows the account and leaves with the shell", async () => {
  signIn(undefined);
  const { rerender, unmount } = render(shell());
  await act(async () => {});
  expect(look()).toBe("lilac");
  signIn("lagoon");
  await act(async () => { rerender(shell()); });
  expect(look()).toBe("lagoon");
  await act(async () => { unmount(); });
  expect(look()).toBeNull();
});

test("a person who has not chosen is asked, and a look they try shows until they leave it", async () => {
  signIn(undefined, { choose_look: true });
  render(shell());
  await act(async () => {});
  fireEvent.click(screen.getByRole("radio", { name: /^Lagoon/ }));
  expect(look()).toBe("lagoon");
  expect(screen.getByTestId("menu-look")).toHaveTextContent("lagoon");
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(look()).toBe("lilac");
});

test.each([["has chosen", "lagoon", {}], ["must pay first", undefined, { choose_look: true, payment_required: true }]])(
  "a person who %s is not asked", async (_, app_look, more) => {
    signIn(app_look, more);
    render(shell());
    await act(async () => {});
    expect(screen.queryByTestId("look-first-choice")).toBeNull();
  });

test.each(["/incidents", "/incidents?incidentId=i1", "/emergency-contacts", "/emergency-workflows", "/care/help", "/billing/success"])(
  "nothing opens over %s; the next ordinary page asks", async (at) => {
    signIn(undefined, { choose_look: true });
    render(shell(at));
    await act(async () => {});
    expect(screen.queryByTestId("look-first-choice")).toBeNull();
    await act(async () => { go("/dashboard/manager"); });
    expect(screen.getByTestId("look-first-choice")).toBeInTheDocument();
  });

test("a saved look stays when the account could not be read again, until the account answers with one", async () => {
  signIn(undefined, { choose_look: true });
  useAuth.mockReturnValue({ ...useAuth(), refreshMe: async () => null });
  api.put.mockResolvedValue({ data: {} });
  const { rerender } = render(shell());
  await act(async () => {});
  fireEvent.click(screen.getByRole("radio", { name: /^Lagoon/ }));
  await act(async () => { fireEvent.click(screen.getByTestId("look-first-save")); });
  expect(screen.queryByTestId("look-first-choice")).toBeNull();
  expect(look()).toBe("lagoon");
  signIn("blue-grey");
  await act(async () => { rerender(shell()); });
  expect(look()).toBe("blue-grey");
});

test("going to an emergency page while trying a look puts the account's look back", async () => {
  signIn(undefined, { choose_look: true });
  render(shell());
  await act(async () => {});
  fireEvent.click(screen.getByRole("radio", { name: /^Lagoon/ }));
  await act(async () => { go("/incidents"); });
  expect(screen.queryByTestId("look-first-choice")).toBeNull();
  expect(look()).toBe("lilac");
});

test("on a phone, a swipe does not open the menu over the choice", async () => {
  const media = window.matchMedia;
  window.matchMedia = () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} });
  try {
    signIn(undefined, { choose_look: true });
    render(shell());
    await act(async () => {});
    await act(async () => { mockSwipe.onOpen(); });
    expect(screen.getAllByRole("dialog")).toEqual([screen.getByTestId("look-first-choice")]);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await act(async () => { mockSwipe.onOpen(); });
    expect(screen.getByRole("dialog")).not.toBe(null);
    expect(screen.queryByTestId("look-first-choice")).toBeNull();
  } finally { window.matchMedia = media; }
});
