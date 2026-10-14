import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import MyBills from "./MyBills";
import { api } from "../lib/api";
let mockUser;
const mockRefresh = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefresh }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const view = () => <MemoryRouter initialEntries={["/my-bills"]}><MyBills /></MemoryRouter>;
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "mixed", role: "barn_manager", barn_id: "barn", minor_status: "adult" };
  api.get.mockImplementation((url) => {
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: true, manage_invoices: true } });
    if (url === "/billing/my-invoices") return Promise.resolve({ data: [{ id: "personal", status: "open", total: 50, due_date: "2099-01-01" }] });
    if (url.endsWith("payment-options")) return Promise.resolve({ data: { rails: [] } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
});

test("staff personal page fetches only scoped personal invoice/provider/package endpoints", async () => {
  render(view());
  expect(await screen.findByTestId("owner-invoice-personal")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Manage invoices" })).toHaveAttribute("href", "/billing");
  const paths = api.get.mock.calls.map(([path]) => path);
  expect(paths).toEqual(expect.arrayContaining(["/billing/my-invoices", "/billing/my-provider-invoices", "/billing/my-package-purchases"]));
  expect(paths).not.toContain("/invoices");
  expect(paths).not.toContain("/provider-invoices");
});

test("adult acceptance is disabled until the exact responsibility is reviewed and checked", async () => {
  let accepted = false;
  mockUser = { ...mockUser, role: "rider" };
  api.get.mockImplementation((url) => {
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: accepted, review_responsibility: !accepted } });
    if (url === "/billing/my-responsibilities") return Promise.resolve({ data: [{ id: "r1", version: 3, status: "pending", issuer_id: "barn", effective_from: "2026-10-01", source_reference: "Contract 7", source_version: "v2", reviewed_terms: "Monthly lessons at the agreed rate." }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementation(() => { accepted = true; return Promise.resolve({ data: {} }); });
  render(view());
  const button = await screen.findByRole("button", { name: "Accept responsibility" });
  expect(button).toBeDisabled();
  expect(screen.getByText("Monthly lessons at the agreed rate.")).toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/billing/my-invoices");
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(button);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/responsibilities/r1/accept", { version: 3, accept_responsibility: true },expect.objectContaining({_expectedUser:"mixed",_expectedBarn:"barn"})));
  await waitFor(() => expect(mockRefresh).toHaveBeenCalledTimes(1));
});

test.each(["unknown", "minor_13_to_17", "under_13"])("%s cannot load any financial projection", (minor_status) => {
  mockUser = { ...mockUser, minor_status };
  render(view());
  expect(screen.getByText("Billing is not available on this account.")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("late previous-account capability response never opens the new account's bills", async () => {
  let finish;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; })).mockResolvedValue({ data: { my_bills: false } });
  const { rerender } = render(view());
  mockUser = { id: "new", role: "rider", minor_status: "adult", barn_id: "elsewhere" };
  rerender(view());
  await screen.findByText("No current billing responsibility is available for this account.");
  await act(async () => finish({ data: { my_bills: true } }));
  expect(screen.queryByTestId("owner-billing-card")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/billing/my-invoices");
});

test("late old-account responsibility acceptance cannot refresh the new identity",async()=>{
 let resolve;api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
 api.get.mockImplementation(url=>Promise.resolve({data:url==="/billing/capabilities"?{my_bills:false,review_responsibility:true}:url==="/billing/my-responsibilities"?[{id:"r1",version:3,status:"pending",reviewed_terms:"Reviewed terms",source_reference:"agreement"}]:[]}));
 const {rerender}=render(view());await screen.findByRole("button",{name:"Accept responsibility"});fireEvent.click(screen.getByRole("checkbox"));fireEvent.click(screen.getByRole("button",{name:"Accept responsibility"}));
 mockUser={id:"new",role:"rider",minor_status:"adult",barn_id:"other"};rerender(view());
 await act(async()=>resolve({data:{status:"active"}}));expect(mockRefresh).not.toHaveBeenCalled();
});

test("an invoice link expands only its matching authorized current-facility invoice", async () => {
  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=personal&facility_id=barn"]}><MyBills /></MemoryRouter>);
  expect(await screen.findByTestId("invoice-expand-personal")).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByTestId("owner-invoice-detail-personal")).toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/invoices/personal");
});

test("an unavailable invoice id cannot load or expand another person's invoice", async () => {
  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=unavailable&facility_id=barn"]}><MyBills /></MemoryRouter>);
  expect(await screen.findByTestId("invoice-expand-personal")).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByText(/This invoice is not available to your account/)).toBeInTheDocument();
  expect(screen.queryByTestId("owner-invoice-unavailable")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url).some(url => url.includes("unavailable"))).toBe(false);
});

test("a different-facility invoice link leaves context unchanged and explains the authorized switch", async () => {
  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=personal&facility_id=another-barn"]}><MyBills /></MemoryRouter>);
  expect(await screen.findByTestId("invoice-expand-personal")).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByText(/Your current facility has not changed/)).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/billing/my-invoices", expect.objectContaining({ _expectedBarn: "barn" }));
  expect(api.get.mock.calls.some(([, config]) => config?._expectedBarn === "another-barn")).toBe(false);
});
