// FF-26-R006, the barn's side: documents a provider handed to this manager show with the horse's provider documents.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
if (!globalThis.crypto?.randomUUID) Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), prepareDailyCheckKey: jest.fn(), subscribe: () => () => {} }));
import { api } from "../lib/api";
import CareLedgerTab from "./CareLedgerTab";

const HANDOFFS = "/me/document-handoffs";
const HANDOFF = { id: "pdh1", horse_id: "h1", horse_name: "Comet", purpose: "certificate", purpose_note: null, provider_user_id: "p1", provider_name: "Dr Avery",
  created_at: "2026-12-08T10:00:00+00:00", documents: [{ id: "d1", kind: "vet_report", title: "Coggins", filename: "coggins.pdf", mime_type: "application/pdf", byte_size: 10,
    uploaded_at: "2026-12-08T09:30:00+00:00" }] };
const serve = (handoffs) => api.get.mockImplementation((url) => (url === HANDOFFS ? handoffs() : Promise.resolve({ data: url === "/horse-ledger/h1"
  ? { horse: { id: "h1", name: "Comet" }, profile: {}, daily_checks: [], alerts: [], history: [] } : { items: [] } })));
// The ledger draws its body again after each of its own re-reads, and the card asks again then, as the provider
// documents list beside it does. Drawn once, it asks once.
const asks = () => api.get.mock.calls.filter(([url]) => url === HANDOFFS).length;

beforeEach(() => { api.get.mockReset(); });

test("while handoffs are switched off (the route answers 404) the ledger shows nothing new", async () => {
  serve(() => Promise.reject(Object.assign(new Error("404"), { response: { status: 404, data: { detail: "Not found" } } })));
  render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
  await waitFor(() => expect(asks()).toBe(1));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByTestId("staff-document-handoffs")).toBeNull();
  expect(asks()).toBe(1);
  // The ledger's own editors open their drafts with a POST when it is drawn; nothing is sent to a handoff route.
  expect(api.post.mock.calls.filter(([url]) => String(url).includes("document-handoffs"))).toEqual([]);
});

test("documents handed to this manager show on the horse's ledger, for this horse only", async () => {
  serve(() => Promise.resolve({ data: { items: [HANDOFF, { ...HANDOFF, id: "pdh2", horse_id: "h2", horse_name: "Dart",
    documents: [{ ...HANDOFF.documents[0], id: "d2", title: "Dart's Coggins" }] }] } }));
  render(<MemoryRouter><CareLedgerTab horseId="h1" /></MemoryRouter>);
  const card = await screen.findByTestId("staff-document-handoffs");
  expect(card).toHaveTextContent("Coggins");
  expect(card).not.toHaveTextContent("Dart's Coggins");
  expect(asks()).toBe(1);
});
