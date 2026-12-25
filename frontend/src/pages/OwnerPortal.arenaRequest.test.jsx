// G1 A14 (V5F-068): an owner's arena request goes to /service-requests, structured,
// and their own arena requests show in the list beside care-ledger requests.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { installArenaNoticeRetry } from "../testSupport/arenaNoticeRetry";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, track: jest.fn(), activeBarn:{get:()=>"barn"} }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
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
import { useAuth } from "../context/AuthContext";
import OwnerPortal from "./OwnerPortal";

const arenaRow = { id: "sr1", type: "arena_use", status: "pending", horse_name: "Comet", arena_name: "Indoor", requested_date: "2026-10-04", requested_time: "09:00", rental_duration: "1_hour", created_at: "2026-09-23T10:00:00Z" };
const ledgerRow = { id: "osr1", request_type: "care_follow_up", status: "new", message: "More turnout please", created_at: "2026-09-22T10:00:00Z" };

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "o1", barn_id: "barn", role: "horse_owner", full_name: "Olive" } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/"))return Promise.resolve({data:{source_version:"sr-source"}});
    if (url === "/owner-portal/horses") return Promise.resolve({ data: [{ id: "h1", name: "Comet" }] });
    if (url.startsWith("/horse-ledger/")) return Promise.resolve({ data: { items: [ledgerRow] } });
    if (url === "/service-requests") return Promise.resolve({ data: [arenaRow] });
    if (url === "/arena-schedule-share") return Promise.reject({ response: { status: 403 } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementation(async(url,body)=>({data:{request_id:body.request_id,adapter:"service_request_editor",action:"create",state:"completed",result:{id:"sr-created",status:"pending"}}}));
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
  await waitFor(()=>expect(screen.getByTestId("sr-horse")).toBeEnabled());
  await userEvent.selectOptions(screen.getByTestId("sr-horse"), "h1");
  await userEvent.selectOptions(screen.getByTestId("sr-type"), "arena_use");
  await userEvent.type(screen.getByTestId("arena-request-name"), "Indoor");
  await userEvent.type(screen.getByTestId("arena-request-date"), "2026-10-04");
  await userEvent.type(screen.getByTestId("arena-request-time"), "09:00");
  await userEvent.selectOptions(screen.getByTestId("arena-request-duration"), "1_hour");
  await userEvent.click(screen.getByTestId("sr-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/service_request_editor/create", expect.objectContaining({base_version:"sr-source",data:{
    horse_id: "h1", type: "arena_use", details: "", arena_name: "Indoor",
    requested_date: "2026-10-04", requested_time: "09:00", rental_duration: "1_hour",
  }}),expect.objectContaining({_expectedUser:"o1",_expectedBarn:"barn"})));
  expect(api.post).not.toHaveBeenCalledWith(expect.stringContaining("/owner-service-requests"), expect.anything());
});

test("an approved arena decision exposes one notice retry through service_decision_portal", async () => {
  useAuth.mockReturnValue({ user: { id: "manager", barn_id: "barn", role: "barn_manager" } });
  const fixture = installArenaNoticeRetry(api, "service_decision_portal", arenaRow);
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const approve = await screen.findByRole("button", { name: "Approve" });
  await waitFor(() => expect(approve).toBeEnabled());
  await userEvent.click(approve);
  expect(await screen.findByText("Request approved. In-app notice: Delivery failed.")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Check Notice Status" }));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === fixture.receiptPath())).toHaveLength(2));
  const retry = await screen.findByRole("button", { name: "Retry Failed Notice" });
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command]);
  await userEvent.click(retry);
  expect(await screen.findByText("Request approved. In-app notice: Delivered to the requester.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry Failed Notice" })).not.toBeInTheDocument();

  const [[, decisionBody]] = api.post.mock.calls;
  expect(fixture.receiptPath().endsWith("/approve/" + decisionBody.request_id)).toBe(true);
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command, fixture.receiptPath() + "/retry"]);
  expect(api.get.mock.calls.filter(([url]) => url === fixture.receiptPath())).toHaveLength(3);
});

// With arena notices off, the decision screen looks as it did before the notice panel. The server names no notice
// operation, so no receipt is read; a decision replayed with one from before the switch went off has its read refused.
test.each([["off", 0], ["unreadable", 1]])("with arena notices off, an approved arena decision shows nothing about notices (%s, %i reads)", async (notice, reads) => {
  useAuth.mockReturnValue({ user: { id: "manager", barn_id: "barn", role: "barn_manager" } });
  const fixture = installArenaNoticeRetry(api, "service_decision_portal", arenaRow, { notice });
  render(<MemoryRouter><OwnerPortal /></MemoryRouter>);
  const approve = await screen.findByRole("button", { name: "Approve" });
  await waitFor(() => expect(approve).toBeEnabled());
  await userEvent.click(approve);
  await waitFor(() => expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command]));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/service-requests").length).toBeGreaterThan(1));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(api.get.mock.calls.filter(([url]) => url.startsWith("/arena-decision-notices/"))).toHaveLength(reads);
  expect(screen.queryByText(/In-app notice/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Check Notice Status" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry Failed Notice" })).not.toBeInTheDocument();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command]);
});
