import React from "react";
import { act, render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import BillingResponsibilities from "./BillingResponsibilities";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { api } from "../lib/api";
jest.mock("../components/BillingPayerChange", () => () => null);
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
let recovery;
beforeEach(() => {
  mockUser={id:"manager",barn_id:"barn",role:"barn_manager"};
  recovery = { status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockReturnValue(recovery); api.post.mockReset(); api.get.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/responsibility-candidates" ? [{ id: "payer", full_name: "Adult Rider", role: "rider" }] : [] }));
});
const load = async () => { render(<MemoryRouter><BillingResponsibilities /></MemoryRouter>); await screen.findByText("New responsibility"); };
const fill = async () => {
  await userEvent.selectOptions(screen.getByLabelText("Adult payer"), "payer");
  await userEvent.type(screen.getByLabelText("Source agreement or evidence reference"), "agreement-1");
  await userEvent.type(screen.getByLabelText("Source version"), "version-1");
  await userEvent.type(screen.getByLabelText("Reviewed services and financial responsibility"), "Adult agrees to pay for weekly private lessons.");
  await userEvent.click(screen.getByRole("checkbox"));
};
test("private restoration keeps substantive terms but never restores issuer consent", async () => {
  await load();
  act(() => useProtectedDraft.mock.calls.at(-1)[0].onRestore({ form: { payer_user_id: "payer", source_reference: "agreement-1", source_version: "v1", reviewed_terms: "Retained terms for adult weekly lessons", issuer_review_confirmed: true } }));
  expect(screen.getByLabelText("Reviewed services and financial responsibility")).toHaveValue("Retained terms for adult weekly lessons");
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  expect(api.post).not.toHaveBeenCalled();
});
test("failure to preserve prevents recording a responsibility and retains editable input", async () => {
  recovery.preserve.mockRejectedValue(new Error("Private storage full"));
  await load(); await fill();
  await userEvent.click(screen.getByRole("button", { name: "Record for payer review" }));
  await screen.findByText("Private storage full");
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Source version")).toBeEnabled();
});
test("an unknown response keeps a frozen request and checks its receipt without another POST", async () => {
  api.post.mockRejectedValue(new Error("Response lost")); await load(); await fill();
  await userEvent.click(screen.getByRole("button", { name: "Record for payer review" }));
  await screen.findByRole("button", { name: "Check the saved request" });
  expect(api.post).toHaveBeenCalledTimes(1); expect(screen.getByRole("checkbox")).toBeDisabled();
  const command = api.post.mock.calls[0][1];
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { state: "complete", responsibility: { id: "recorded" } } : [] }));
  await userEvent.click(screen.getByRole("button", { name: "Check the saved request" }));
  await waitFor(() => expect(recovery.complete).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledWith(`/billing/responsibilities/create-receipts/${command.request_id}`,expect.objectContaining({_expectedUser:"manager",_expectedBarn:"barn"}));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(recovery.preserve).toHaveBeenCalledWith(expect.objectContaining({ pendingCreate: {request_id:command.request_id,state:"unknown"}, form: expect.not.objectContaining({ issuer_review_confirmed: expect.anything() }) }));
});

test("a late save from the old account cannot clear the new account's private editor",async()=>{
 let resolve;api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
 const {rerender}=render(<MemoryRouter><BillingResponsibilities/></MemoryRouter>);await screen.findByText("New responsibility");await fill();
 await userEvent.click(screen.getByRole("button",{name:"Record for payer review"}));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
 mockUser={id:"different",barn_id:"other",role:"barn_manager"};rerender(<MemoryRouter><BillingResponsibilities/></MemoryRouter>);
 await screen.findByText("New responsibility");fireEvent.change(screen.getByLabelText("Source version"),{target:{value:"new-account-input"}});
 await act(async()=>resolve({data:{id:"saved-old"}}));
 expect(recovery.complete).not.toHaveBeenCalled();expect(screen.getByLabelText("Source version")).toHaveValue("new-account-input");
 expect(api.post.mock.calls[0][2]).toEqual(expect.objectContaining({_expectedUser:"manager",_expectedBarn:"barn"}));
});
test("changing reviewed details clears fresh confirmation",async()=>{
 await load();await fill();expect(screen.getByRole("checkbox")).toBeChecked();
 fireEvent.change(screen.getByLabelText("Source version"),{target:{value:"changed-version"}});
 expect(screen.getByRole("checkbox")).not.toBeChecked();
});
