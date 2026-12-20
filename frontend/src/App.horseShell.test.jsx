// FF-01-R006 (c)(f): the owner's horse page and a shared ledger open inside the signed-in app, so whoever opens one has
// the app's page area and their own role's menu around it, as on the other pages in the app's shell. Each route keeps
// its own role list, and the shared ledger page still decides what it shows from the server's answer.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { useAuth } from "./context/AuthContext";
import { api } from "./lib/api";
import App from "./App";

jest.mock("./context/AuthContext", () => ({ AuthProvider: ({ children }) => children, useAuth: jest.fn() }));
jest.mock("./lib/api", () => ({ ...jest.requireActual("./lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));
jest.mock("./components/NotificationsBell", () => () => null);
jest.mock("./components/ProfileMenu", () => () => null);
jest.mock("./components/LaunchMoment", () => () => null);
// The owner's horse page reads a great deal; a stand-in that names its horse is enough to see where it sits.
jest.mock("./pages/OwnerCareLedger", () => function MockOwnerCareLedger() {
  const { horseId } = require("react-router-dom").useParams();
  return <p data-testid="owner-horse-page">Horse {horseId}</p>;
});

const signIn = (role) => useAuth.mockReturnValue({ loading: false,
  user: { id: "person-1", role, full_name: "Synthetic person", barn_id: "barn-a" } });
const open = (path) => { window.history.pushState({}, "", path); return render(<App />); };
// The role's own menu, as the shell's sidebar shows it: one entry per group, named for the role (roleNavigation.js). The
// name may go on to say the group is the current one.
const menuGroup = async (name) => (await Promise.all((await screen.findAllByTestId("sidebar"))
  .map((bar) => within(bar).findAllByRole("button", { name: new RegExp(`^${name}\\b`) }).catch(() => [])))).flat();

beforeEach(() => {
  sessionStorage.clear();
  api.get.mockReset().mockImplementation((path) => Promise.reject(path.endsWith("/ledger-view")
    ? Object.assign(new Error("not shared"), { response: { status: 404, data: { detail: "Not found" } } })
    : new Error("offline")));
});

test.each([["horse_owner", "My Horse"], ["parent", "Guardian"]])(
  "a %s opening a horse sees it inside the app, with their own menu", async (role, group) => {
    signIn(role);
    open("/owner/horses/h1");
    const page = await screen.findByTestId("owner-horse-page");
    expect(page).toHaveTextContent("Horse h1");
    expect(page.closest("main")).not.toBeNull();                          // the app's page area holds it
    expect((await menuGroup(group)).length).toBeGreaterThan(0);
  });

test("the horse page still refuses a role its route never let in", async () => {
  signIn("veterinarian");
  open("/owner/horses/h1");
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-horse-page")).toBeNull();
});

test.each([["veterinarian", "Provider"], ["horse_owner", "My Horse"]])(
  "a %s opening a shared ledger gets the page's own answer inside the app, with their own menu", async (role, group) => {
    signIn(role);
    open("/horses/h1/ledger-view");
    const answer = await screen.findByTestId("ledger-view-unavailable");   // the page read the server and was refused
    expect(api.get.mock.calls.some(([path]) => path === "/horses/h1/ledger-view")).toBe(true);
    expect(answer.closest("main")).not.toBeNull();
    expect((await menuGroup(group)).length).toBeGreaterThan(0);
  });

// The shell's page area fades in. An animation that holds its last frame keeps a transform on that area, and a page's
// fixed drawer (the owner's horse page has two) is then placed in the scrolled page area rather than over the window,
// so it opens out of view. The fade must leave nothing behind once it ends.
test("the fade-in on the shell's page area leaves no transform behind once it ends", () => {
  const fs = require("fs");
  const path = require("path");
  const css = fs.readFileSync(path.join(__dirname, "index.css"), "utf8");
  const tailwind = fs.readFileSync(path.join(__dirname, "..", "tailwind.config.js"), "utf8");
  const fades = [...css.matchAll(/animation:\s*fadeInUp[^;}]*/g), ...tailwind.matchAll(/'fade-in':\s*'[^']*'/g)].map((m) => m[0]);
  expect(fades.length).toBeGreaterThanOrEqual(5);
  expect(fades.filter((rule) => /\b(both|forwards)\b/.test(rule))).toEqual([]);
  expect(fs.readFileSync(path.join(__dirname, "components", "AppShell.jsx"), "utf8"))
    .toMatch(/<main className="[^"]*\banimate-fade-in\b/);
});
