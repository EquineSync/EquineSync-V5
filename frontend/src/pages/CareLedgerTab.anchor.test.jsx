// FF-09-R009: links from Today and the Care home land on the care plan or the history section of the ledger.
import React from "react";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: () => () => {} }));
import { api } from "../lib/api";
import CareLedgerTab from "./CareLedgerTab";

let scrolled;
beforeEach(() => {
  scrolled = [];
  Element.prototype.scrollIntoView = function () { scrolled.push(this.id); };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/horse-ledger/h1"
    ? { horse: { id: "h1", name: "Comet" }, profile: {}, daily_checks: [], alerts: [], history: [] } : { items: [] } }));
});
afterEach(() => { delete Element.prototype.scrollIntoView; window.history.replaceState(null, "", "/"); });

for (const anchor of ["care-plan", "care-history"]) {
  test(`#${anchor} scrolls to that section once the ledger has loaded`, async () => {
    window.history.replaceState(null, "", `/horses/h1?tab=care#${anchor}`);
    // The landing reads the router's address, which in the app is the browser's (BrowserRouter).
    render(<MemoryRouter initialEntries={[`/horses/h1?tab=care#${anchor}`]}><CareLedgerTab horseId="h1" /></MemoryRouter>);
    // The section first, then the scroll: the effect that scrolls runs after the ledger is drawn, so on a runner that
    // stalls during the draw a single wait can run out between the two (main run 49528368916).
    await waitFor(() => expect(document.getElementById(anchor)).not.toBeNull(), { timeout: 4000 });
    await waitFor(() => expect(scrolled).toContain(anchor));
  });
}

// The walk on staging (24 Dec): the sections above #care-history finish loading after the ledger first shows and push
// it down (1031 px in a 775 px view after 1.2 s). The link keeps the reader on it while that happens.
test("#care-history stays in view while the sections above it finish loading", async () => {
  const realRect = Element.prototype.getBoundingClientRect;
  let top = 900;
  // jsdom lays nothing out: the history's top is whatever this test says, and a scroll brings it to the top.
  Element.prototype.getBoundingClientRect = function rect() {
    const at = this.id === "care-history" ? top : 0;
    return { top: at, bottom: at + 10, left: 0, right: 0, width: 0, height: 10 };
  };
  Element.prototype.scrollIntoView = function scroll() { scrolled.push(this.id); if (this.id === "care-history") top = 0; };
  try {
    window.history.replaceState(null, "", "/horses/h1?tab=care#care-history");
    render(<MemoryRouter initialEntries={["/horses/h1?tab=care#care-history"]}><CareLedgerTab horseId="h1" /></MemoryRouter>);
    await waitFor(() => expect(scrolled).toEqual(["care-history"]), { timeout: 4000 });
    top = 1031;   // a section above finished loading and the history moved down
    await waitFor(() => expect(scrolled).toEqual(["care-history", "care-history"]), { timeout: 2000 });
    expect(top).toBe(0);
  } finally { Element.prototype.getBoundingClientRect = realRect; }
});

test("no anchor, no scroll", async () => {
  render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-ledger/h1", expect.anything()));
  expect(scrolled).toEqual([]);
});

// #1469 B items (15 Nov 2026): the merge form links to the plan's changes by their own anchor, so #care-plan stays one
// element, the tab's top.
test("the plan's changes have their own anchor beside #care-plan, each id once", async () => {
  render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
  await waitFor(() => expect(document.getElementById("care-plan-changes")).not.toBeNull());
  expect(document.querySelectorAll("#care-plan")).toHaveLength(1);
  expect(document.querySelectorAll("#care-plan-changes")).toHaveLength(1);
});
