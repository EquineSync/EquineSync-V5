import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import BillingAgeConfirmation from "./BillingAgeConfirmation";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
const needsConfirmation = { status: "confirmation_required", eligible: false, can_confirm: true,
  evidence_method: null, policy_id: "billing-age-self-declaration-v1", reason: "Confirm your own billing eligibility." };
const eligible = { ...needsConfirmation, status: "eligible", eligible: true, can_confirm: false, evidence_method: "self_declared" };
const requestId = "11111111-2222-4333-8444-555555555555";
const completed = (eligibility = eligible) => ({ state: "completed", request_id: requestId, eligibility });
const onConfirmed = jest.fn();
let options, recovery;
const input = () => screen.getByLabelText("Your date of birth");
const checkbox = () => screen.getByRole("checkbox");
const confirm = () => screen.getByRole("button", { name: "Confirm billing eligibility" });
const enterDeclaration = () => {
  fireEvent.change(input(), { target: { value: "1990-01-02" } }); fireEvent.click(checkbox());
};
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "owner", barn_id: "barn", role: "horse_owner" };
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => requestId } });
  recovery = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation((value) => { options = value; return recovery; });
  api.post.mockResolvedValue({ data: completed() }); api.get.mockResolvedValue({ data: completed() });
  onConfirmed.mockResolvedValue();
});

test("confirmation requires editable private recovery, date and explicit declaration", async () => {
  recovery.ready = false; recovery.status = "preparing";
  const view = render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  expect(input()).toBeDisabled(); expect(confirm()).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
  recovery.ready = true; recovery.status = "ready";
  view.rerender(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  fireEvent.change(input(), { target: { value: "1990-01-02" } }); expect(confirm()).toBeDisabled();
  fireEvent.click(checkbox()); fireEvent.click(confirm());
  await waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/billing/age-confirmation", {
    request_id: requestId, birthdate: "1990-01-02", confirm_accuracy: true, policy_id: needsConfirmation.policy_id,
  }, expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn" }));
  expect(recovery.preserve).toHaveBeenCalledWith({ form: { birthdate: "1990-01-02", confirm_accuracy: true, policy_id: needsConfirmation.policy_id }, pendingConfirmation: { request_id: requestId, state: "unknown" } });
  expect(recovery.complete).toHaveBeenCalledTimes(1);
});

test("restoring a private date never restores declaration approval or posts automatically", async () => {
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  await act(async () => options.onRestore({ form: { birthdate: "1990-01-02", confirm_accuracy: true, policy_id: needsConfirmation.policy_id } }));
  expect(input()).toHaveValue("1990-01-02"); expect(checkbox()).not.toBeChecked(); expect(confirm()).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  await act(async () => { expect(await options.onSubmit()).toBe(false); });
  expect(api.post).not.toHaveBeenCalled();
});

test("editing a previously checked date requires a fresh declaration", () => {
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); expect(confirm()).toBeEnabled();
  fireEvent.change(input(), { target: { value: "1991-02-03" } });
  expect(checkbox()).not.toBeChecked(); expect(confirm()).toBeDisabled();
});

test.each([400, 403, 404, 409, 422])("definitive %s rejection retains the date and resets approval", async (status) => {
  api.post.mockRejectedValue({ response: { status, data: { detail: "Account information needs review." } } });
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent("Account information needs review.");
  expect(input()).toHaveValue("1990-01-02"); expect(checkbox()).not.toBeChecked();
  expect(recovery.preserve).toHaveBeenLastCalledWith({ form: { birthdate: "1990-01-02", confirm_accuracy: false, policy_id: needsConfirmation.policy_id }, pendingConfirmation: null });
  expect(onConfirmed).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});

test("private preservation failure performs no official request and retains raw input", async () => {
  recovery.preserve.mockRejectedValue(new Error("storage unavailable"));
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was submitted");
  expect(api.post).not.toHaveBeenCalled(); expect(input()).toHaveValue("1990-01-02"); expect(checkbox()).not.toBeChecked();
});

test("a lost response checks only the existing receipt, and 404 cannot cause another POST", async () => {
  api.post.mockRejectedValue(new Error("lost response")); api.get.mockRejectedValue({ response: { status: 404 } });
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  const check = await screen.findByRole("button", { name: "Check confirmation outcome" });
  await waitFor(() => expect(check).toBeEnabled()); fireEvent.click(check);
  expect(await screen.findByRole("alert")).toHaveTextContent("No completed confirmation was found");
  expect(api.get).toHaveBeenCalledWith(`/billing/age-confirmation/receipts/${requestId}`, expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn" }));
  expect(api.post).toHaveBeenCalledTimes(1); expect(onConfirmed).not.toHaveBeenCalled();
  expect(options.value.pendingConfirmation).toEqual({ request_id: requestId, state: "unknown" });
  api.get.mockResolvedValue({ data: completed() }); fireEvent.click(check);
  await waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("restored pending confirmation can be reconciled even when the current billing status is eligible", async () => {
  render(<BillingAgeConfirmation eligibility={eligible} onConfirmed={onConfirmed} />);
  expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  await act(async () => options.onRestore({ form: { birthdate: "1990-01-02", confirm_accuracy: true }, pendingConfirmation: { request_id: requestId, state: "unknown" } }));
  expect(api.post).not.toHaveBeenCalled(); expect(api.get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Check confirmation outcome" }));
  await waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(1));
  expect(api.post).not.toHaveBeenCalled();
});

test("a completed receipt with a new review restriction refreshes eligibility without claiming current approval", async () => {
  api.post.mockResolvedValue({ data: completed({ ...eligible, status: "review_required", eligible: false, reason: "Review required." }) });
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  await waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(1));
  expect(screen.queryByText(/identity verified/i)).not.toBeInTheDocument();
});

test("a malformed success receipt leaves the original request pending for review", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", request_id: "different", eligibility: eligible } });
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  await screen.findByRole("button", { name: "Check confirmation outcome" });
  expect(onConfirmed).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});

test("acknowledged confirmation with failed private cleanup remains visible and retries cleanup only", async () => {
  recovery.complete.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent("confirmation was recorded, but private draft cleanup needs attention");
  expect(screen.getByText("Your age declaration is confirmed for billing. Other billing permissions still apply.")).toBeInTheDocument();
  expect(onConfirmed).not.toHaveBeenCalled(); expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "Confirm billing eligibility" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry private draft cleanup" }));
  await waitFor(() => expect(onConfirmed).toHaveBeenCalledWith(eligible));
  expect(recovery.complete).toHaveBeenCalledTimes(2); expect(api.post).toHaveBeenCalledTimes(1); expect(api.get).not.toHaveBeenCalled();
});

test("a later billing refresh failure cannot relabel an acknowledged confirmation as unknown", async () => {
  onConfirmed.mockRejectedValueOnce(new Error("refresh unavailable"));
  render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent("Your confirmation was recorded. Billing access could not refresh.");
  expect(screen.queryByRole("button", { name: "Check confirmation outcome" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Refresh billing access" }));
  await waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(2));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a late previous-account response cannot confirm the new account or expose the old date", async () => {
  let finish; api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const view = render(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  enterDeclaration(); fireEvent.click(confirm()); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  mockUser = { id: "new-owner", barn_id: "other", role: "horse_owner" };
  view.rerender(<BillingAgeConfirmation eligibility={needsConfirmation} onConfirmed={onConfirmed} />);
  await act(async () => finish({ data: completed() }));
  expect(onConfirmed).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(screen.queryByDisplayValue("1990-01-02")).not.toBeInTheDocument();
});
