// G1 A14 (V5F-068): an owner's arena request goes to /service-requests, structured,
// and their own arena requests show in the list beside care-ledger requests.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, track: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner", full_name: "Olive" } }) }));
jest.mock("../components/Logo", () => ({ Logo: () => null }));
jest.mock("../components/CuratedTimeline", () => () => null);
jest.mock("../components/OwnerDigestCard", () => () => null);
jest.mock("../components/OwnerUpdatesFeed", () => () => null);
jest.mock("../components/OwnerBillingCard", () => () => null);
jest.mock("../components/TrainerPackagesShop", () => () => null);
jest.mock("../components/OwnerUpcomingCard", () => () => null);
jest.mock("../components/LeaseeGrantsPanel", () => ({ MyLeaseeAccessCard: () => null }));
jest.mock("../components/HorseLedgerAccessPanel", () => ({ MyLedgerAccessCard: () => null }));

import { api } from "../lib/api";
import OwnerPortal from "./OwnerPortal";

const arenaRow = { id: "sr1", type: "arena_use", status: "pending", horse_name: "Comet", arena_name: "Indoor", requested_date: "2026-10-04", requested_time: "09:00", rental_duration: "1_hour", created_at: "2026-09-23T10:00:00Z" };
const ledgerRow = { id: "osr1", request_type: "care_follow_up", status: "new", message: "More turnout please", created_at: "2026-09-22T10:00:00Z" };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    if (url.startsWith("/horse-ledger/")) return Promise.resolve({ data: { items: [ledgerRow] } });
    if (url === "/service-requests") return Promise.resolve({ data: [arenaRow] });
    if (url === "/arena-schedule-share") return Promise.reject({ response: { status: 403 } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: { ...arenaRow } });
});

test("the list carries the owner's arena request beside care-ledger requests, newest first", async () => {
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  expect(await screen.findByText(/Indoor · 2026-10-04 09:00 · 1 hour/)).toBeInTheDocument();
  expect(await screen.findByText(/More turnout please/)).toBeInTheDocument();
  const rows = screen.getAllByText(/arena use|care follow up/i).map((el) => el.textContent);
  expect(rows[0]).toMatch(/arena use/i);
});

test("an arena request is posted structured to /service-requests, not as a ledger note", async () => {
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  await screen.findByRole("option", { name: "Comet" });
  await userEvent.selectOptions(screen.getByTestId("sr-horse"), "h1");
  await userEvent.selectOptions(screen.getByTestId("sr-type"), "arena_use");
  await userEvent.type(screen.getByTestId("arena-request-name"), "Indoor");
  await userEvent.type(screen.getByTestId("arena-request-date"), "2026-10-04");
  await userEvent.type(screen.getByTestId("arena-request-time"), "09:00");
  await userEvent.selectOptions(screen.getByTestId("arena-request-duration"), "1_hour");
  await userEvent.click(screen.getByTestId("sr-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-requests", {
    horse_id: "h1", type: "arena_use", details: null, arena_name: "Indoor",
    requested_date: "2026-10-04", requested_time: "09:00", rental_duration: "1_hour",
  }));
  expect(api.post).not.toHaveBeenCalledWith(expect.stringContaining("/owner-service-requests"), expect.anything());
});
