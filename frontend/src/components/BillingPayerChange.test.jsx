import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import BillingPayerChange from "./BillingPayerChange";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { api } from "../lib/api";
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const rows = [{ id: "old", version: 1, accepted_version: 1, status: "active", payer_name: "Original Adult", subject_name: "Horse", source_reference: "original" }, { id: "new", version: 2, accepted_version: 2, status: "active", payer_name: "New Adult", subject_name: "Horse", source_reference: "replacement" }];
let recovery;
beforeEach(() => {
  recovery = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockReturnValue(recovery); api.get.mockReset(); api.post.mockReset();
  api.get.mockResolvedValue({ data: { items: [{ kind: "draft_invoice", id: "draft", label: "INV-123", service_date: "2098-01-01" }] } });
  api.post.mockResolvedValue({ data: { preview_id: "preview-1", effective_date: "2098-01-01", items: [{ kind: "draft_invoice", id: "draft", label: "INV-123", service_date: "2098-01-01", from_payer: "Original Adult", to_payer: "New Adult" }], history_access: "No historical access granted." } });
});
async function prepare() {
  render(<BillingPayerChange rows={rows} context="author:barn" />);
  await userEvent.selectOptions(screen.getByLabelText("Current responsibility"), "old");
  await screen.findByText("INV-123 · 2098-01-01");
  await userEvent.selectOptions(screen.getByLabelText("Replacement responsibility"), "new");
  await userEvent.click(screen.getByLabelText("Include this unissued draft"));
  await userEvent.click(screen.getByRole("button", { name: "Preview exact changes" }));
  await screen.findByText("Review affected items");
}
test("exact preview is required and it does not grant historical access", async () => {
  await prepare();
  expect(api.post).toHaveBeenCalledWith("/billing/payer-changes/preview", expect.objectContaining({ source_assignment_version: 1, target_assignment_version: 2, items: [{ kind: "draft_invoice", id: "draft" }] }));
  expect(screen.getByRole("button", { name: "Apply reviewed payer changes" })).toBeDisabled();
  expect(screen.getByText("No historical access granted.")).toBeInTheDocument();
  await userEvent.click(screen.getByLabelText("I reviewed these specific changes."));
  api.post.mockResolvedValue({ data: { status: "complete", outcomes: [{ kind: "draft_invoice", id: "draft", status: "applied" }] } });
  await userEvent.click(screen.getByRole("button", { name: "Apply reviewed payer changes" }));
  await screen.findByText("Selected payer changes applied.");
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingApply: { preview_id: "preview-1" } }));
  expect(recovery.complete).toHaveBeenCalledTimes(1);
});
test("unknown apply outcome uses receipt lookup without a second apply", async () => {
  await prepare(); await userEvent.click(screen.getByLabelText("I reviewed these specific changes."));
  api.post.mockRejectedValue(new Error("Lost response"));
  await userEvent.click(screen.getByRole("button", { name: "Apply reviewed payer changes" }));
  await screen.findByRole("button", { name: "Check payer change receipt" });
  expect(api.post).toHaveBeenCalledTimes(2);
  api.get.mockResolvedValue({ data: { status: "partial", outcomes: [{ kind: "draft_invoice", id: "draft", status: "not_applied", reason: "Changed concurrently" }] } });
  await userEvent.click(screen.getByRole("button", { name: "Check payer change receipt" }));
  await screen.findByText(/Some selected items were not applied/);
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.get).toHaveBeenLastCalledWith("/billing/payer-changes/preview-1/receipt");
});
test("recovery restores selection but never restores confirmation or posts", async () => {
  render(<BillingPayerChange rows={rows} context="author:barn" />);
  await act(async () => useProtectedDraft.mock.calls.at(-1)[0].onRestore({ form: { source_assignment_id: "old", target_assignment_id: "new", items: [{ kind: "draft_invoice", id: "draft" }] }, pendingApply: { preview_id: "saved-preview" }, confirmed: true }));
  expect(screen.getByRole("button", { name: "Check payer change receipt" })).toBeInTheDocument();
  expect(screen.queryByLabelText("I reviewed these specific changes.")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
test("private preservation failure prevents apply", async () => {
  await prepare(); await userEvent.click(screen.getByLabelText("I reviewed these specific changes."));
  recovery.preserve.mockRejectedValue(new Error("Storage full"));
  await userEvent.click(screen.getByRole("button", { name: "Apply reviewed payer changes" }));
  await screen.findByText("Storage full");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(recovery.complete).not.toHaveBeenCalled();
});
test("changed selection invalidates the reviewed preview", async () => {
  await prepare(); await userEvent.click(screen.getByLabelText("I reviewed these specific changes."));
  await userEvent.selectOptions(screen.getByLabelText("Replacement responsibility"), "");
  expect(screen.queryByText("Review affected items")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Apply reviewed payer changes" })).not.toBeInTheDocument();
});
test("candidate load failure offers retry without claiming an empty account", async () => {
  api.get.mockRejectedValueOnce(new Error("Offline"));
  render(<BillingPayerChange rows={rows} context="author:barn" />);
  await userEvent.selectOptions(screen.getByLabelText("Current responsibility"), "old");
  await screen.findByRole("button", { name: "Retry affected items" });
  expect(screen.queryByText(/No eligible drafts/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Retry affected items" }));
  await screen.findByText("INV-123 · 2098-01-01");
});
test("unfinished recurring month input is privately retained before selecting it", async () => {
  api.get.mockResolvedValue({ data: { items: [{ kind: "recurring_period", id: "charge", label: "Monthly board" }] } });
  render(<BillingPayerChange rows={rows} context="author:barn" />);
  await userEvent.selectOptions(screen.getByLabelText("Current responsibility"), "old");
  const month = await screen.findByLabelText("Billing month for Monthly board");
  fireEvent.change(month, { target: { value: "2098-02" } });
  expect(useProtectedDraft.mock.calls.at(-1)[0].value.form.periods).toEqual({ charge: "2098-02" });
  expect(useProtectedDraft.mock.calls.at(-1)[0].value.form.items).toEqual([]);
  await userEvent.click(screen.getByRole("button", { name: "Select or remove this month" }));
  expect(useProtectedDraft.mock.calls.at(-1)[0].value.form.items).toEqual([{ kind: "recurring_period", id: "charge", period: "2098-02" }]);
});
