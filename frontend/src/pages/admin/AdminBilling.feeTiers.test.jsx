// FD39 retires tier authoring; current read-only billing operations remain available.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("../../lib/api", () => ({ api: {get:jest.fn(),put:jest.fn(),post:jest.fn()}, parseDate:(value)=>new Date(value) }));
import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";
beforeEach(()=>{jest.clearAllMocks();api.get.mockResolvedValue({data:{items:[],total:0,next_cursor:null}});});
test("retired fee authoring is absent and the payment ledger is still available",async()=>{
  render(<AdminBilling/>);
  expect(await screen.findByTestId("admin-billing-payments-empty")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-billing-tab-tiers")).not.toBeInTheDocument();
  expect(api.get.mock.calls.every(([url])=>!url.includes("fee-tier"))).toBe(true);
  expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});
test.each([["events","admin-billing-events-empty"],["dunning","admin-billing-dunning-empty"],["kyc","admin-billing-kyc"]])("%s remains a read-only operational surface",async(tab,result)=>{
  render(<AdminBilling/>);await userEvent.click(screen.getByTestId(`admin-billing-tab-${tab}`));
  expect(await screen.findByTestId(result)).toBeInTheDocument();
  await waitFor(()=>expect(screen.getByTestId(`admin-billing-tab-${tab}`)).toHaveAttribute("aria-selected","true"));
  expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});
