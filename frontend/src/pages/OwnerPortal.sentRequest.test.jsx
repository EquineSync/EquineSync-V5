// FD-27 (lead, #1700, 29 Nov 00:37Z): a request the barn sends as its author sent it, because the horse's owner
// removed them, reads "Sent on <date>" and nothing after it; never another horse's name, never an empty status.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, track: jest.fn(), activeBarn:{get:()=>"barn"} }));
const OWNER = { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" };
const mockAuth = { user: OWNER };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../components/Logo", () => ({ Logo: () => null }));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/OwnerDigestCard", () => () => null);
jest.mock("../components/OwnerUpdatesFeed", () => () => null);
jest.mock("../components/OwnerBillingCard", () => () => null);
jest.mock("../components/TrainerPackagesShop", () => () => null);
jest.mock("../components/OwnerUpcomingCard", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => ({ MyLeaseeAccessCard: () => null }));
jest.mock("../components/HorseLedgerAccessPanel", () => ({ MyLedgerAccessCard: () => null }));

jest.mock("../hooks/useProtectedDraft",()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));
jest.mock("../components/onboarding/OperationalRecoveryStatus",()=>()=>null);
import { api } from "../lib/api";
import OwnerPortal from "./OwnerPortal";

// The server never sends a sent row's horse name or the barn's note (core/service_request_fence.as_sent); they are here so the
// screen is shown to ignore them even if one arrived.
const sentRow = { id: "sr9", type: "arena_use", status: "sent", horse_id: "h_gone", horse_name: "Fenced", arena_name: "Indoor",
  requested_date: "2026-12-01", requested_time: "10:00", rental_duration: "1_hour", details: "Flat work",
  decline_reason: "Arena closed", created_at: "2026-11-20T10:00:00Z" };
const pendingRow = { id: "sr8", type: "farrier", status: "pending", horse_id: "h1", horse_name: "Comet", details: "Trim",
  created_at: "2026-11-21T10:00:00Z" };
let rows = [sentRow];

beforeEach(() => {
  mockAuth.user = OWNER;
  rows = [sentRow];
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/"))return Promise.resolve({data:{source_version:"sr-source"}});
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    if (url.startsWith("/horse-ledger/")) return Promise.resolve({ data: { items: [] } });
    if (url === "/service-requests") return Promise.resolve({ data: rows });
    if (url === "/arena-schedule-share") return Promise.reject({ response: { status: 403 } });
    return Promise.resolve({ data: [] });
  });
});

test("a request sent as its author sent it reads Sent on its date, with nothing after it", async () => {
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByText("Sent on 2026-11-20T10:00:00Z")).toBeInTheDocument();
  expect(screen.getByText(/Flat work/)).toBeInTheDocument();
  expect(screen.queryByTestId("arena-request-under-review-sr9")).toBeNull();
  expect(screen.queryByText(/Note from the barn/)).toBeNull();
  expect(screen.queryByText(/Arena closed/)).toBeNull();
});

test("it never borrows another horse's name for its own", async () => {
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const row = (await screen.findByText("Sent on 2026-11-20T10:00:00Z")).closest(".py-3");
  expect(row).toHaveTextContent(/^Horse — arena use/i);
  expect(row).not.toHaveTextContent("Comet");
  expect(row).not.toHaveTextContent("Fenced");
});

test("a barn lead is offered no decision on a request sent as its author sent it", async () => {
  mockAuth.user = { id: "m1", barn_id: "barn", role: "barn_manager", full_name: "Mia" };
  rows = [sentRow, pendingRow];
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByTestId("approve-sr8")).toBeInTheDocument();   // the control: a pending request is decided here
  expect(screen.getByText("Sent on 2026-11-20T10:00:00Z")).toBeInTheDocument();
  expect(screen.queryByTestId("approve-sr9")).toBeNull();
  expect(screen.queryByTestId("decline-sr9")).toBeNull();
});
