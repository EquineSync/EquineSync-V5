// FF-01-R006 (c)(f): the owner's horse page, a shared ledger and Horse Transfers open inside the signed-in app, so whoever
// opens one has the app's page area and their own role's menu around it, as on the other pages in the app's shell. Each
// route keeps its own role list, and the shared ledger page still decides what it shows from the server's answer.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import { useAuth } from "./context/AuthContext";
import { api } from "./lib/api";
import App from "./App";

jest.mock("./context/AuthContext", () => ({ AuthProvider: ({ children }) => children, useAuth: jest.fn() }));
jest.mock("./lib/api", () => ({ ...jest.requireActual("./lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));
jest.mock("./components/NotificationsBell", () => () => null);
jest.mock("./components/ProfileMenu", () => () => null);
jest.mock("./components/LaunchMoment", () => () => null);
// The owner's horse page reads a great deal; a stand-in that names its horse is enough to see where it sits. One test
// renders the page itself, to count the landmarks around it.
let mockRealHorsePage = false;
jest.mock("./pages/OwnerCareLedger", () => {
  const RealOwnerCareLedger = jest.requireActual("./pages/OwnerCareLedger").default;
  return function MockOwnerCareLedger(props) {
    const { horseId } = require("react-router-dom").useParams();
    if (mockRealHorsePage) return <RealOwnerCareLedger {...props} />;
    return <p data-testid="owner-horse-page">Horse {horseId}</p>;
  };
});

const signIn = (role) => useAuth.mockReturnValue({ loading: false,
  user: { id: "person-1", role, full_name: "Synthetic person", barn_id: "barn-a" } });
const open = (path) => { window.history.pushState({}, "", path); return render(<App />); };
// The role's own menu, as the shell's sidebar shows it: one entry per group, named for the role (roleNavigation.js). The
// name may go on to say the group is the current one.
const menuGroup = async (name) => (await Promise.all((await screen.findAllByTestId("sidebar"))
  .map((bar) => within(bar).findAllByRole("button", { name: new RegExp(`^${name}\\b`) }).catch(() => [])))).flat();

beforeEach(() => {
  mockRealHorsePage = false;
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

test("the horse page itself sits in the shell's page area, with no main landmark of its own", async () => {
  mockRealHorsePage = true;
  signIn("horse_owner");
  open("/owner/horses/h1");
  await waitFor(() => expect(api.get.mock.calls.some(([path]) => String(path).includes("h1"))).toBe(true));
  expect(screen.getAllByRole("main")).toHaveLength(1);                     // the shell's, so a screen reader finds one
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

// Horse Transfers is linked from five role menus (roleNavigation.js), and a veterinarian, whose menu doesn't link it, is
// let in too. The page itself renders: its read is refused offline here, and it says so inside the app.
test.each([["horse_owner", "My Horse"], ["parent", "Guardian"], ["barn_manager", "Manager"], ["veterinarian", "Provider"]])(
  "a %s opening Horse Transfers sees it inside the app, with their own menu", async (role, group) => {
    signIn(role);
    open("/horse-transfers");
    const page = await screen.findByTestId("horse-transfers-page");
    expect(page).toHaveTextContent("Transfers couldn't be loaded.");
    expect(page.closest("main")).not.toBeNull();                          // the app's page area holds it
    expect(screen.getAllByRole("main")).toHaveLength(1);                     // and the page adds no main landmark
    expect((await menuGroup(group)).length).toBeGreaterThan(0);
  });

test("one horse's transfers open inside the app too", async () => {
  signIn("horse_owner");
  open("/horse-transfers?horse_id=h1");
  const page = await screen.findByTestId("horse-transfers-page");
  expect(api.get.mock.calls.some(([path, config]) => path === "/horse-transfers/pending" && config?.params?.horse_id === "h1"))
    .toBe(true);
  expect(page.closest("main")).not.toBeNull();
});

// The shell's page area fades in. Holding the fade's last frame ("both") kept a transform on it, which made it the
// containing block of every fixed drawer inside it, so a drawer sat in the scrolled area, out of view.
const fs = require("fs");
const path = require("path");
const read = (...parts) => fs.readFileSync(path.join(__dirname, ...parts), "utf8");
const sources = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
  const full = path.join(dir, entry.name);
  if (entry.isDirectory()) return sources(full);
  return /\.(js|jsx)$/.test(entry.name) && !/\.test\.(js|jsx)$/.test(entry.name) ? [full] : [];
});
const utility = (name) => name.split(":").pop().replace(/^-/, "");

test("every fade-in rule ends without holding its last frame", () => {
  const rules = [...read("index.css").matchAll(/\.animate-fade-in[^{]*\{[^}]*\}/g)].map((m) => m[0]);
  const tailwind = [...read("..", "tailwind.config.js").matchAll(/'fade-in':\s*'[^']*'/g)].map((m) => m[0]);
  expect(rules.length).toBeGreaterThanOrEqual(4);
  expect(tailwind).toHaveLength(1);
  expect([...rules, ...tailwind].filter((rule) => /\b(both|forwards)\b/.test(rule))).toEqual([]);
});

test("the shell's page area holds what is placed inside it, with no transform of its own", () => {
  const shell = read("components", "AppShell.jsx");
  const mains = [...shell.matchAll(/<main className="([^"]*)"/g)];
  expect(mains).toHaveLength(1);
  const classes = mains[0][1].split(/\s+/);
  // relative: an absolutely placed element inside a page (a screen-reader label, a hidden radio) is placed and clipped
  // within the scrolled page area, not against the window, where it would lengthen the whole document.
  expect(classes).toContain("relative");
  expect(classes.filter((name) => /^(transform|translate|scale|rotate|skew|perspective|filter|blur|brightness|contrast|drop-shadow|grayscale|hue-rotate|invert|saturate|sepia|backdrop|will-change)/
    .test(utility(name)))).toEqual([]);
});

test("the shell's header stays above a page's menus, and under a page's drawers", () => {
  // The held transform also kept everything in the page area under the header (z-20). Without it a page's own menu
  // (Billing's quick add, z-20) would cover the header's search and bell panels; drawers are z-50 and above.
  const header = read("components", "AppShell.jsx").match(/<header className="([^"]*)"/)[1].split(/\s+/);
  const z = header.map((name) => name.match(/^z-(\d+)$/)).filter(Boolean).map((m) => Number(m[1]));
  expect(z).toHaveLength(1);
  expect(z[0]).toBeGreaterThanOrEqual(40);
  expect(z[0]).toBeLessThan(50);
});

test("no menu placed inside a page sits above the shell's header", () => {
  // With no stacking context on the page area, a page's absolute, relative or sticky element at z-40 or more would paint
  // over the header's search and bell panels. The header's own files are skipped (their panels sit inside its z-40), as
  // is components/ui, whose Radix content is portaled into the body.
  const own = new Set(["components/AppShell.jsx", "components/NotificationsBell.jsx"].map((name) => path.join(__dirname, name)));
  const offenders = sources(__dirname).filter((file) => !own.has(file) && !file.includes(`${path.sep}components${path.sep}ui${path.sep}`))
    .flatMap((file) => [...fs.readFileSync(file, "utf8").matchAll(/"([^"\n]*)"|'([^'\n]*)'|`([^`]*)`/g)]
      .map((m) => m[1] ?? m[2] ?? m[3]).filter((value) => {
        const names = value.split(/\s+/).map(utility);
        const placed = names.some((name) => ["absolute", "relative", "sticky"].includes(name)) && !names.includes("fixed");
        return placed && names.some((name) => Number((name.match(/^z-\[?(\d+)\]?$/) || [])[1]) >= 40);
      })
      .map((value) => `${path.relative(__dirname, file)}: ${value}`));
  expect(offenders).toEqual([]);
});

test("an element that fades in has no transform of its own, which the fade would replace while it runs", () => {
  // Every string in the source that names the fade, so a className, a {"..."} or one cn()/clsx() argument counts; each
  // string is read alone, so classes split across two arguments are not joined.
  const offenders = sources(__dirname).flatMap((file) => [...fs.readFileSync(file, "utf8").matchAll(/"([^"\n]*)"|'([^'\n]*)'|`([^`]*)`/g)]
    .map((m) => m[1] ?? m[2] ?? m[3]).filter((value) => /\banimate-fade-in/.test(value))
    .filter((value) => value.split(/\s+/).some((name) => /^(transform|translate|scale|rotate|skew)/.test(utility(name))))
    .map((value) => `${path.relative(__dirname, file)}: ${value}`));
  expect(offenders).toEqual([]);
});
