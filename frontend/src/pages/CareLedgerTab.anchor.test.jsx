// FF-09-R009: links from Today and the Care home land on the care plan or the history section of the ledger.
import React from "react";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), subscribe: () => () => {} }));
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
    render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
    // The section first, then the scroll: the effect that scrolls runs after the ledger is drawn, so on a runner that
    // stalls during the draw a single wait can run out between the two (main run 49528368916).
    await waitFor(() => expect(document.getElementById(anchor)).not.toBeNull(), { timeout: 4000 });
    await waitFor(() => expect(scrolled).toContain(anchor));
  });
}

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
