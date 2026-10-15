const mockExecute = jest.fn();
jest.mock("../hooks/useFinanceEditor", () => ({ __esModule:true, default:()=>({disabled:false,locked:false,busy:false,pending:null,recovery:{status:"inactive"},capture:()=>()=>true,requestConfig:{},execute:mockExecute}) }));
// F-25-1: a rider record carries an age; older records are flagged for staff.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } };
});
import { api } from "../lib/api";
import Riders from "./Riders";

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/riders") return Promise.resolve({ data: [
      { id: "r1", full_name: "Legacy Rider", needs_age: true },
      { id: "r2", full_name: "Adult Rider", age: 30, minor_status: "adult", needs_age: false },
    ] });
    if (url === "/invoices/payers") return Promise.resolve({ data: [{ id: "owner-1", full_name: "Olive Owner", role: "horse_owner" }] });
    return Promise.resolve({ data: [] });
  });
  api.put.mockReset(); api.put.mockResolvedValue({ data: {} }); mockExecute.mockReset(); mockExecute.mockResolvedValue({data:{ok:true}});
});

test("a rider with no age is flagged and staff record it", async () => {
  render(<MemoryRouter><Riders /></MemoryRouter>);
  expect(await screen.findByTestId("rider-needs-age-r1")).toHaveTextContent("no payment can be taken");
  expect(screen.queryByTestId("rider-needs-age-r2")).not.toBeInTheDocument();
  await userEvent.type(screen.getByTestId("rider-age-input-r1"), "16");
  await userEvent.click(screen.getByTestId("rider-age-save-r1"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("age", { target_id:"r1", payload:{ age: 16 } }));
});

test("the paying account control shows only on an adult rider", async () => {
  render(<MemoryRouter><Riders /></MemoryRouter>);
  expect(await screen.findByTestId("rider-account-r2")).toBeInTheDocument();
  expect(screen.queryByTestId("rider-account-r1")).not.toBeInTheDocument();
});
