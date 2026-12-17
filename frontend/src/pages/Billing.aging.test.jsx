import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { toast } from "sonner";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
let mockRestoredSendAttempts;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: ({ adapter, onRestore }) => {
  const React = require("react");
  const restored = React.useRef(false);
  React.useEffect(() => {
    if (adapter === "invoice_send_attempts" && mockRestoredSendAttempts && !restored.current) {
      restored.current = true;
      onRestore({ attempts: mockRestoredSendAttempts });
    }
  }, [adapter, onRestore]);
  return { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true),
    update: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: fn => fn() };
} }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), warning: jest.fn(), error: jest.fn() } }));
const basis = (extra = {}) => ({version:"facility-invoice-aging-v1",basis:"current_facility_setting",basis_version:"a".repeat(64),status:"ready",issuer_timezone:"America/Chicago",...extra});
let invoice, currentBasis;
beforeEach(() => {
  jest.clearAllMocks(); mockRestoredSendAttempts=null; currentBasis=basis();
  invoice={id:"aging",invoice_number:"INV-A",owner_id:"owner",owner_name:"Owner",status:"draft",issue_date:"2099-10-16",due_date:"2099-11-01",items:[],total:25};
  useAuth.mockReturnValue({user:{id:"issuer",barn_id:"barn-a",role:"barn_manager",minor_status:"adult"}});
  api.get.mockImplementation(async path=>({data:path==="/invoices"?[invoice]:path==="/billing/aging-basis"?currentBasis:[]}));
  api.post.mockResolvedValue({data:{...invoice,status:"open",delivery:{inbox:true,email:{status:"disabled"}}}});
});
const show=()=>render(<MemoryRouter><Billing /></MemoryRouter>);
const openReview=async()=>{
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  await userEvent.click(screen.getByTestId("send-aging"));
};
test("a barn with no zone is told before the invoice goes out",async()=>{
  currentBasis=basis({status:"unavailable",issuer_timezone:null,zone_missing:true});
  show();await openReview();
  expect(await screen.findByTestId("barn-zone-missing")).toHaveTextContent("even if one is set later");
  expect(screen.getByRole("link",{name:"Set the barn's time zone"})).toHaveAttribute("href","/settings");
});
test("a signup with no barn yet isn't sent to a card it can't use",async()=>{
  useAuth.mockReturnValue({user:{id:"issuer",barn_id:"acct_owner_x",role:"barn_owner",workspace:"private",minor_status:"adult"}});
  currentBasis=basis({status:"unavailable",issuer_timezone:null,zone_missing:true});
  show();await openReview();
  await screen.findByTestId("invoice-aging-review");
  await screen.findByText(/overdue status will be unavailable/);
  expect(screen.queryByTestId("barn-zone-missing")).not.toBeInTheDocument();
});
test("an unavailable basis that isn't about the barn's zone doesn't ask for one",async()=>{
  currentBasis=basis({status:"unavailable",issuer_timezone:null,zone_missing:false});
  show();await openReview();
  await screen.findByTestId("invoice-aging-review");
  expect(await screen.findByText(/overdue status will be unavailable/)).toBeInTheDocument();
  expect(screen.queryByTestId("barn-zone-missing")).not.toBeInTheDocument();
});
const confirm=async()=>{
  await userEvent.click(await screen.findByRole("checkbox",{name:"I reviewed the invoice due date and facility timezone"}));
  await userEvent.click(screen.getByTestId("send-date-keep-aging"));
};

test("first issue requires explicit review even with a complete future-dated draft",async()=>{
  show();await openReview();
  expect(await screen.findByText(/Facility timezone: America\/Chicago/)).toHaveTextContent("Due 2099-11-01");
  expect(screen.getByTestId("send-date-keep-aging")).toBeDisabled();expect(api.post).not.toHaveBeenCalled();
  await confirm();await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/invoices/aging/send",{request_id:expect.any(String),aging_basis_version:"a".repeat(64)}));
});

test("stale basis rejection requires fresh unchecked review and a new command, never auto retry",async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:"invoice_aging_basis_changed"}}}});
  show();await openReview();await confirm();
  await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("facility timezone changed")));
  const first=api.post.mock.calls[0][1];currentBasis=basis({basis_version:"b".repeat(64),issuer_timezone:"America/Denver"});
  await userEvent.click(screen.getByTestId("send-aging"));
  expect(await screen.findByRole("checkbox",{name:/I reviewed the invoice due date/})).not.toBeChecked();
  expect(screen.getByTestId("send-date-keep-aging")).toBeDisabled();expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByText(/Facility timezone: America\/Denver/)).toBeVisible();await confirm();
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toMatchObject({aging_basis_version:"b".repeat(64)});expect(api.post.mock.calls[1][1].request_id).not.toBe(first.request_id);
});

test("lost send acknowledgement retains its reviewed token despite a later timezone change",async()=>{
  api.post.mockRejectedValueOnce(new Error("response lost"));show();await openReview();await confirm();
  await waitFor(()=>expect(toast.error).toHaveBeenCalled());const first=api.post.mock.calls[0][1];
  currentBasis=basis({basis_version:"b".repeat(64),issuer_timezone:"America/Denver"});
  const reads=api.get.mock.calls.filter(([p])=>p==="/billing/aging-basis").length;
  await userEvent.click(screen.getByRole("button", { name: "Retry original Send" }));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(first);expect(api.get.mock.calls.filter(([p])=>p==="/billing/aging-basis")).toHaveLength(reads);
});

test("a reviewed unavailable basis permits issuance without inventing a timezone",async()=>{
  currentBasis=basis({status:"unavailable",issuer_timezone:null});show();await openReview();
  expect(await screen.findByText(/Facility timezone unavailable/)).toBeVisible();await confirm();
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/invoices/aging/send",expect.objectContaining({aging_basis_version:"a".repeat(64)})));
});

test("malformed preview cannot authorize issuance and retry starts unchecked",async()=>{
  currentBasis={};show();await openReview();
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not verify");expect(screen.getByTestId("send-date-keep-aging")).toBeDisabled();
  currentBasis=basis();await userEvent.click(screen.getByRole("button",{name:"Retry timezone review"}));
  expect(await screen.findByRole("checkbox",{name:/I reviewed/})).not.toBeChecked();expect(api.post).not.toHaveBeenCalled();
});

test("entering a required due date invalidates the previous confirmation",async()=>{
  invoice={...invoice,due_date:null};show();await openReview();
  await userEvent.click(await screen.findByRole("checkbox",{name:/I reviewed/}));
  fireEvent.change(screen.getByLabelText("Required invoice due date"),{target:{value:"2099-11-02"}});
  expect(screen.getByRole("checkbox",{name:/I reviewed/})).not.toBeChecked();expect(screen.getByTestId("send-date-keep-aging")).toBeDisabled();
});

test("issued resend preserves its original basis and does not require a new issuance review",async()=>{
  invoice={...invoice,status:"open",sent_at:"2026-10-16T12:00:00Z"};show();await openReview();
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/invoices/aging/send",{request_id:expect.any(String)}));
  expect(api.get.mock.calls.some(([p])=>p==="/billing/aging-basis")).toBe(false);
});

test("late old-context preview cannot restore its timezone or approval",async()=>{
  let resolve;const get=api.get.getMockImplementation();api.get.mockImplementation(path=>path==="/billing/aging-basis"?new Promise(done=>{resolve=done;}):get(path));
  const view=show();await openReview();const oldResolve=resolve;
  expect(screen.getByRole("dialog", { name: /Review invoice INV-A/ })).toBeVisible();
  useAuth.mockReturnValue({user:{id:"other",barn_id:"barn-b",role:"barn_manager"}});view.rerender(<MemoryRouter><Billing /></MemoryRouter>);
  await act(async()=>oldResolve({data:basis({issuer_timezone:"Pacific/Honolulu"})}));
  expect(await screen.findByTestId("invoice-group-toggle-owner")).toBeVisible();
  expect(screen.queryByText(/Pacific\/Honolulu/)).not.toBeInTheDocument();
  expect(screen.queryByRole("dialog", { name: /Review invoice INV-A/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /I reviewed the invoice due date/ })).not.toBeInTheDocument();
  expect(screen.queryByTestId("send-date-keep-aging")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});


test("reopened pending send restores the exact reviewed request without a fresh basis or regenerated body", async () => {
  const saved = { request_id: "recovered-send-request", aging_basis_version: "a".repeat(64),
    issue_date: "2099-10-17", due_date: "2099-12-31", attachment_review_hash: "old-reviewed-attachment" };
  mockRestoredSendAttempts = { aging: saved };
  currentBasis = basis({ basis_version: "b".repeat(64), issuer_timezone: "Asia/Tokyo" });
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(await screen.findByRole("button", { name: "Retry original Send" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith("/invoices/aging/send", saved);
  expect(api.get.mock.calls.some(([path]) => path === "/billing/aging-basis")).toBe(false);
  expect(screen.queryByRole("checkbox", { name: /I reviewed the invoice due date/ })).not.toBeInTheDocument();
});
