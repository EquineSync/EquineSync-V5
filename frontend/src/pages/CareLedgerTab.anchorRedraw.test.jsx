// FF-09-R009: a link to the care plan or the history lands once, when the section is in the page, however React groups
// its draws.
import React, { useEffect, useSyncExternalStore } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
const mockQueueListeners = [];
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: (fn) => { mockQueueListeners.push(fn); return () => {}; } }));
import { api } from "../lib/api";
import CareLedgerTab from "./CareLedgerTab";

const LEDGER = { horse: { id: "h1", name: "Comet" }, profile: {}, daily_checks: [], alerts: [], history: [] };
const ledgerReads = () => api.get.mock.calls.filter(([url]) => url === "/horse-ledger/h1").length;
const answerLedgerWith = (answer) => api.get.mockImplementation((url) => Promise.resolve(
  url === "/horse-ledger/h1" ? answer : { data: { items: [] } }));

let scrolled;
beforeEach(() => {
  scrolled = [];
  mockQueueListeners.length = 0;
  api.get.mockReset();
  Element.prototype.scrollIntoView = function () { scrolled.push(this.id); };
});
afterEach(() => { delete Element.prototype.scrollIntoView; window.history.replaceState(null, "", "/"); });

for (const anchor of ["care-plan", "care-history"]) {
  test(`#${anchor} is reached when another update makes React draw before loading ends`, async () => {
    // A store's update is drawn at once. Sent as the ledger's answer is read, it makes React draw with the answer
    // kept and "Loading" still shown, before the read's .finally clears it.
    let version = 0, notify = () => {};
    const drewWhileLoading = [];
    const OtherStore = () => {
      const seen = useSyncExternalStore((fn) => { notify = fn; return () => {}; }, () => version);
      useEffect(() => { if (seen) drewWhileLoading.push(!!screen.queryByTestId("horse-ledger-loading")); }, [seen]);
      return null;
    };
    answerLedgerWith({ get data() { version += 1; notify(); return LEDGER; } });
    window.history.replaceState(null, "", `/horses/h1?tab=care#${anchor}`);
    // The landing reads the router's address, which in the app is the browser's (BrowserRouter).
    render(<MemoryRouter initialEntries={[`/horses/h1?tab=care#${anchor}`]}><OtherStore /><CareLedgerTab horseId="h1" /></MemoryRouter>);
    await waitFor(() => expect(document.getElementById(anchor)).not.toBeNull(), { timeout: 4000 });
    expect(drewWhileLoading).toEqual([true]);   // the draw this test is about did happen
    await waitFor(() => expect(scrolled).toEqual([anchor]));
  });
}

test("a later reload leaves the page where the reader has it", async () => {
  answerLedgerWith({ data: LEDGER });
  window.history.replaceState(null, "", "/horses/h1?tab=care#care-history");
  render(<MemoryRouter initialEntries={["/horses/h1?tab=care#care-history"]}><CareLedgerTab horseId="h1" /></MemoryRouter>);
  await waitFor(() => expect(document.getElementById("care-history")).not.toBeNull(), { timeout: 4000 });
  await waitFor(() => expect(scrolled).toEqual(["care-history"]));
  // A queued check finishing its send reloads the ledger, as a saved edit does: "Loading" is shown, then the ledger.
  act(() => mockQueueListeners.forEach((fn) => fn([{ meta: { horse_id: "h1" }, state: "synced" }])));
  expect(screen.getByTestId("horse-ledger-loading")).toBeTruthy();
  await waitFor(() => expect(document.getElementById("care-history")).not.toBeNull(), { timeout: 4000 });
  await act(async () => {});   // the effects of that draw have run
  expect(ledgerReads()).toBe(2);
  expect(scrolled).toEqual(["care-history"]);
});
