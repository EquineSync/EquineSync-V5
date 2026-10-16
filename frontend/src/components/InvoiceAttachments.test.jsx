import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InvoiceAttachments, { InvoiceAttachmentReview } from "./InvoiceAttachments";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { sealRecovery } from "../lib/recoveryLifecycle";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
const file = { id: "attachment-1", name: "Receipt.pdf", type: "application/pdf", size: 4, sha256: "a".repeat(64) };
let click;
beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "payer", barn_id: "barn-a", role: "horse_owner" } });
  URL.createObjectURL = jest.fn(() => "blob:local"); URL.revokeObjectURL = jest.fn();
  click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  api.get.mockResolvedValue({ data: new Blob(["test"]) });
});
afterEach(() => click.mockRestore());

test("official attachment download uses current context and always revokes its local URL", async () => {
  render(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  await userEvent.click(screen.getByRole("button", { name: "Download Receipt.pdf" }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledWith("/invoices/invoice-a/attachments/attachment-1", { _expectedUser: "payer", _expectedBarn: "barn-a", responseType: "blob" });
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:local");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["context", "seal", "files"])("a late download after %s changes cannot produce a file", async (change) => {
  let resolve; api.get.mockImplementation(() => new Promise((done) => { resolve = done; }));
  const view = render(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  await userEvent.click(screen.getByRole("button", { name: "Download Receipt.pdf" }));
  if (change === "context") {
    useAuth.mockReturnValue({ user: { id: "other", barn_id: "barn-b", role: "horse_owner" } });
    view.rerender(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  } else if (change === "seal") await act(() => sealRecovery());
  else view.rerender(<InvoiceAttachments invoiceId="invoice-a" attachments={[]} />);
  await act(async () => resolve({ data: new Blob(["old private bytes"]) }));
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(click).not.toHaveBeenCalled();
});

test("a denied file displays no raw foreign ID, name or amount from an error", async () => {
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Foreign-ID secret.pdf $9999" } } });
  render(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  await userEvent.click(screen.getByRole("button", { name: "Download Receipt.pdf" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This attachment is unavailable");
  expect(document.body).not.toHaveTextContent(/Foreign-ID|secret.pdf|9999/);
  expect(click).not.toHaveBeenCalled();
});

test.each(["actor", "source"])("new %s download remains usable and old completion cannot unlock the new request", async (change) => {
  let finishOld, finishNew;
  api.get.mockImplementationOnce(() => new Promise((done) => { finishOld = done; }))
    .mockImplementationOnce(() => new Promise((done) => { finishNew = done; }));
  const view = render(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  await userEvent.click(screen.getByRole("button", { name: "Download Receipt.pdf" }));
  if (change === "actor") useAuth.mockReturnValue({ user: { id: "other", barn_id: "barn-b", role: "horse_owner" } });
  const next = { ...file, id: "new-file", name: "Current.pdf" };
  view.rerender(<InvoiceAttachments invoiceId="invoice-b" attachments={[next]} />);
  expect(screen.queryByRole("button", { name: "Download Receipt.pdf" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Download Current.pdf" }));
  expect(api.get).toHaveBeenCalledTimes(2);
  await act(async () => finishOld({ data: new Blob(["old"]) }));
  expect(click).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Downloading…" })).toBeDisabled();
  await act(async () => finishNew({ data: new Blob(["new"]) }));
  expect(click).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Download Current.pdf" })).toBeEnabled();
});

test("changed attachment version requires a new unchecked review of the current payer", async () => {
  api.get.mockImplementation(async () => ({ data: { invoice_id: "invoice-a", attachments: [file],
    payer: { id: "payer", display_name: "Payer A" }, attachment_review_hash: "b".repeat(64) } }));
  const onConfirm = jest.fn();
  const view = render(<InvoiceAttachmentReview invoice={{ id: "invoice-a", owner_id: "payer", attachment_version: 1 }} onConfirm={onConfirm} onCancel={() => {}} />);
  await userEvent.click(await screen.findByRole("checkbox", { name: /approve sharing/ }));
  api.get.mockResolvedValue({ data: { invoice_id: "invoice-a", attachments: [file], payer: { id: "payer-b", display_name: "Payer B" }, attachment_review_hash: "c".repeat(64) } });
  view.rerender(<InvoiceAttachmentReview invoice={{ id: "invoice-a", owner_id: "payer-b", attachment_version: 2 }} onConfirm={onConfirm} onCancel={() => {}} />);
  expect(await screen.findByText("Recipient: Payer B")).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /approve sharing/ })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Continue to send" })).toBeDisabled();
  expect(onConfirm).not.toHaveBeenCalled();
});

test.each(["minor_13_to_17", "unknown"])("age transition to %s immediately hides prior metadata and rejects late download", async (minor_status) => {
  let resolve; api.get.mockImplementation(() => new Promise((done) => { resolve = done; }));
  const view = render(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  await userEvent.click(screen.getByRole("button", { name: "Download Receipt.pdf" }));
  useAuth.mockReturnValue({ user: { id: "payer", barn_id: "barn-a", role: "horse_owner", minor_status } });
  view.rerender(<InvoiceAttachments invoiceId="invoice-a" attachments={[file]} />);
  expect(document.body).not.toHaveTextContent("Receipt.pdf");
  await act(async () => resolve({ data: new Blob(["old bytes"]) }));
  expect(click).not.toHaveBeenCalled();
  view.rerender(<InvoiceAttachmentReview invoice={{ id: "invoice-a", attachments: [file] }} onConfirm={() => {}} onCancel={() => {}} />);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("authorized owner invoice detail offers its safe attachment list and no issuer approval controls", async () => {
  api.get.mockResolvedValue({ data: [{ id: "invoice-a", status: "open", total: 12, attachments: [file], items: [], issue_date: "2026-10-15" }] });
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("invoice-expand-invoice-a"));
  expect(screen.getByRole("button", { name: "Download Receipt.pdf" })).toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /approve sharing/ })).not.toBeInTheDocument();
});
