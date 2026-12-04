import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import usePrivateAttachments from "../hooks/usePrivateAttachments";
import { toast } from "sonner";
import InvoiceDraftAttachments from "../components/InvoiceDraftAttachments";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));

const today = new Intl.DateTimeFormat("sv-SE").format(new Date());
const file = { attachment_id: "file-1", name: "Receipt.pdf", type: "application/pdf", size: 4, sha256: "a".repeat(64), state: "ready" };
const officialFile = { id: "official-1", name: file.name, type: file.type, size: file.size, sha256: file.sha256 };
const refs = [{ private_draft_id: "private-1", private_attachment_id: file.attachment_id }];
const draft = { id: "invoice-1", owner_id: "payer-1", owner_name: "Original Payer", status: "draft", invoice_number: "INV-A",
  issue_date: today, due_date: "2099-11-01", items: [{ description: "Board", amount: 12 }], total: 12,
  attachments: [officialFile], attachment_version: 1 };
let invoices, files, recovery, composer, privateState;
beforeEach(() => {
  jest.clearAllMocks(); invoices = []; files = [];
  useAuth.mockReturnValue({ user: { id: "issuer", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" } });
  recovery = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true),
    complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() };
  useProtectedDraft.mockImplementation((options) => { if (options.adapter === "invoice_composer") composer = options; return recovery; });
  privateState = { ready: true, busy: false, draftId: "private-1", error: "", preserve: jest.fn(async () => { files = [file]; return file; }), sync: jest.fn() };
  usePrivateAttachments.mockImplementation(() => ({ ...privateState, files }));
  api.get.mockImplementation(async (url) => ({ data: url === "/invoices" ? invoices : url === "/billing/aging-basis" ? {version:"facility-invoice-aging-v1",basis:"current_facility_setting",basis_version:"d".repeat(64),issuer_timezone:"America/Chicago",status:"ready"} : url === "/invoices/payers"
    ? [{ id: "payer-1", full_name: "Original Payer" }] : url.endsWith("/attachment-review")
      ? { invoice_id: draft.id, attachments: [officialFile], attachment_version: 1,
        payer: { id: "payer-1", display_name: "Current Reviewed Payer" }, attachment_review_hash: "b".repeat(64) } : [] }));
  api.post.mockImplementation(async (url) => ({ data: url === "/invoices" ? draft : { ...draft, status: "open", delivery: { inbox: true, email: { status: "disabled" } } } }));
});
const reviewAging = async () => {
  await userEvent.click(await screen.findByRole("checkbox", {name:"I reviewed the invoice due date and facility timezone"}));
  await userEvent.click(screen.getByTestId("send-date-keep-invoice-1"));
};
const mount = () => render(<MemoryRouter><Billing /></MemoryRouter>);
const fill = async () => {
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "payer-1");
  fireEvent.change(screen.getByTestId("new-invoice-line-desc-0"), { target: { value: "Board" } });
  fireEvent.change(screen.getByTestId("new-invoice-line-amount-0"), { target: { value: "12." } });
  fireEvent.change(screen.getByTestId("new-invoice-due"), { target: { value: "2099-11-01" } });
};
const openSaved = async () => {
  await userEvent.click((await screen.findByTestId("invoice-group-payer-1")).querySelector("button"));
  await userEvent.click(await screen.findByTestId("send-invoice-1"));
};

test("explicit Send preserves bytes and saves a draft once, then requires a separate file/payer approval", async () => {
  mount(); await fill();
  const actual = new File(["test"], "Receipt.pdf", { type: "application/pdf" });
  await userEvent.upload(screen.getByLabelText("Add invoice attachments"), actual);
  expect(privateState.preserve).toHaveBeenCalledWith(actual);
  expect(usePrivateAttachments).toHaveBeenLastCalledWith({ adapter: "invoice_composer", subjectId: null, recordId: null, sourceVersion: null });
  await waitFor(() => expect(screen.getByTestId("new-invoice-send")).toBeEnabled());
  expect(screen.getByLabelText(/Receipt.pdf/)).toBeChecked();
  expect(composer.value.form.attachment_refs).toEqual(refs);
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("new-invoice-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({ status: "draft", attachment_refs: refs })));
  expect(api.post.mock.calls).toHaveLength(1);
  expect(recovery.preserve).toHaveBeenCalledWith(expect.objectContaining({ form: expect.objectContaining({ attachment_refs: refs }) }));
  expect(recovery.complete).toHaveBeenCalledTimes(1);
  expect(await screen.findByText("This invoice is saved as an unsent draft. Cancel keeps the draft without sharing it.")).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /approve sharing/ })).not.toBeChecked();
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("restored selected file must be ready; restoration never creates, sends or restores approval", async () => {
  files = [{ ...file, state: "device_only" }];
  mount();
  act(() => composer.onRestore({ form: { owner_id: "payer-1", issue_date: today, due_date: "2099-11-01", notes: "retained", attachment_refs: refs },
    lines: [{ id: "line", description: "Board", quantity: "1.", unit_amount: "12." }] }));
  expect(await screen.findByLabelText(/Receipt.pdf/)).toBeChecked();
  expect(screen.getByTestId("new-invoice-submit")).toBeDisabled();
  expect(screen.getByTestId("new-invoice-send")).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog", { name: "Review invoice attachments" })).not.toBeInTheDocument();
});

test("saved files require fresh current-payer review and an unchecked explicit choice before Send", async () => {
  invoices = [draft]; mount(); await openSaved();
  expect(await screen.findByText("Recipient: Current Reviewed Payer")).toBeInTheDocument();
  const approval = screen.getByRole("checkbox", { name: /approve sharing/ });
  expect(approval).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Continue to send" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(approval);
  await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
  await reviewAging();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/invoice-1/send", { request_id: expect.any(String), aging_basis_version: "d".repeat(64), attachment_review_hash: "b".repeat(64) }));
});

test("cancel and reopen does not retain approval; definite stale review rejection requests new review", async () => {
  invoices = [draft]; mount(); await openSaved();
  await userEvent.click(await screen.findByRole("checkbox", { name: /approve sharing/ }));
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await userEvent.click(screen.getByTestId("send-invoice-1"));
  expect(await screen.findByRole("checkbox", { name: /approve sharing/ })).not.toBeChecked();
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: { code: "invoice_attachment_review_required" } } } });
  await userEvent.click(screen.getByRole("checkbox", { name: /approve sharing/ }));
  await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
  await reviewAging();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Review the current attachments and payer before sending this invoice."));
  await userEvent.click(screen.getByTestId("send-invoice-1"));
  expect(await screen.findByRole("checkbox", { name: /approve sharing/ })).not.toBeChecked();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a late attachment-review response after actor/facility change does not expose files or enable Send", async () => {
  invoices = [draft]; let resolve;
  const get = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...rest) => url.endsWith("attachment-review") ? new Promise((done) => { resolve = done; }) : get(url, ...rest));
  const view = mount(); await openSaved();
  const oldResolve = resolve;
  expect(screen.getByRole("dialog", { name: "Review invoice attachments" })).toBeVisible();
  invoices = [];
  useAuth.mockReturnValue({ user: { id: "other", barn_id: "barn-b", role: "barn_manager" } });
  view.rerender(<MemoryRouter><Billing /></MemoryRouter>);
  await act(async () => oldResolve({ data: { invoice_id: draft.id, attachments: [officialFile], payer: { id: "payer-1", display_name: "PRIVATE PAYER" }, attachment_review_hash: "b".repeat(64) } }));
  expect(screen.queryByText("Recipient: PRIVATE PAYER")).not.toBeInTheDocument();
  expect(screen.queryByText(officialFile.name, { exact: true })).not.toBeInTheDocument();
  expect(await screen.findByText("No invoices yet.")).toBeVisible();
  expect(screen.queryByRole("dialog", { name: "Review invoice attachments" })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: /approve sharing/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Continue to send" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("unknown creation checks the same receipt despite unavailable files, without another create or Send", async () => {
  mount();
  const pending = { request_id: "original-request", body: { attachment_refs: refs }, phase: "submitted" };
  act(() => composer.onRestore({ form: { owner_id: "payer-1", issue_date: today, due_date: "", notes: "", attachment_refs: refs },
    lines: [{ id: "line", description: "Board", quantity: "1.", unit_amount: "12." }], pendingCreate: pending }));
  const get = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...rest) => url.includes("create-receipts") ? Promise.resolve({ data: { state: "complete", invoice: draft } }) : get(url, ...rest));
  await userEvent.click(await screen.findByRole("button", { name: "Check invoice creation" }));
  await waitFor(() => expect(recovery.complete).toHaveBeenCalled());
  expect(api.get).toHaveBeenCalledWith("/invoices/create-receipts/original-request");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["network", "unknown409"])("an unresolved %s send retains the exact reviewed hash and command identity on an explicit original Send retry", async (kind) => {
  invoices = [draft]; mount(); await openSaved();
  await userEvent.click(await screen.findByRole("checkbox", { name: /approve sharing/ }));
  api.post.mockRejectedValueOnce(kind === "network" ? new Error("response lost") : { response: { status: 409, data: { detail: "Still processing" } } });
  await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
  await reviewAging();
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  const sentBody = api.post.mock.calls[0][1];
  const reviewReads = api.get.mock.calls.filter(([url]) => url.endsWith("attachment-review")).length;
  await userEvent.click(screen.getByRole("button", { name: "Retry original Send" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(sentBody);
  expect(sentBody.attachment_review_hash).toBe("b".repeat(64));
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("attachment-review"))).toHaveLength(reviewReads);
});

test("terminal Send CAS rejection releases only that attempt and requires fresh unchecked review before a new command", async () => {
  invoices = [draft]; mount(); await openSaved();
  await userEvent.click(await screen.findByRole("checkbox", { name: /approve sharing/ }));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "invoice_send_rejected", message: "Changed" } } } });
  await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
  await reviewAging();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("The invoice changed before sending. Review its current details and attachments before starting a new send."));
  const rejectedRequest = api.post.mock.calls[0][1].request_id;
  const get = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...rest) => url.endsWith("attachment-review") ? Promise.resolve({ data: {
    invoice_id: draft.id, attachments: [officialFile], attachment_version: 2,
    payer: { id: "payer-current", display_name: "New Current Payer" }, attachment_review_hash: "c".repeat(64),
  } }) : get(url, ...rest));
  await userEvent.click(screen.getByTestId("send-invoice-1"));
  expect(await screen.findByText("Recipient: New Current Payer")).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /approve sharing/ })).not.toBeChecked();
  expect(api.post).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("checkbox", { name: /approve sharing/ }));
  await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
  await reviewAging();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toMatchObject({ attachment_review_hash: "c".repeat(64) });
  expect(api.post.mock.calls[1][1].request_id).not.toBe(rejectedRequest);
});

test("date choice carries the fresh attachment review into the same explicit Send", async () => {
  invoices = [{ ...draft, issue_date: "2020-01-01" }]; mount(); await openSaved();
  await userEvent.click(await screen.findByRole("checkbox", { name: /approve sharing/ }));
  await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(await screen.findByRole("checkbox", {name:"I reviewed the invoice due date and facility timezone"}));
  await userEvent.click(await screen.findByTestId("send-date-today-invoice-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/invoice-1/send", {
    request_id: expect.any(String), issue_date: today, aging_basis_version: "d".repeat(64), attachment_review_hash: "b".repeat(64),
  }));
});

test("unchecking a private file excludes it from the invoice without deleting retained bytes", async () => {
  mount(); await fill();
  await userEvent.upload(screen.getByLabelText("Add invoice attachments"), new File(["test"], "Receipt.pdf", { type: "application/pdf" }));
  await userEvent.click(await screen.findByRole("checkbox", { name: /Receipt.pdf/ }));
  expect(screen.getByText("Unchecked files remain private and are not included in this invoice.")).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("attachment_refs");
  expect(api.delete).not.toHaveBeenCalled();
});

test("new-context upload remains usable while an old upload is pending and ignores the old result", async () => {
  let finishOld, finishNew;
  privateState.preserve.mockImplementationOnce(() => new Promise((done) => { finishOld = done; }))
    .mockImplementationOnce(() => new Promise((done) => { finishNew = done; }));
  const onChange = jest.fn(), onStatus = jest.fn();
  const props = { selected: [], onChange, onStatus, disabled: false };
  const view = render(<InvoiceDraftAttachments {...props} />);
  await userEvent.upload(screen.getByLabelText("Add invoice attachments"), new File(["old"], "old.pdf", { type: "application/pdf" }));
  useAuth.mockReturnValue({ user: { id: "new-issuer", barn_id: "barn-b", role: "barn_manager" } });
  privateState.draftId = "private-b";
  view.rerender(<InvoiceDraftAttachments {...props} />);
  await userEvent.upload(screen.getByLabelText("Add invoice attachments"), new File(["new"], "new.pdf", { type: "application/pdf" }));
  expect(privateState.preserve).toHaveBeenCalledTimes(2);
  await act(async () => finishOld({ ...file, attachment_id: "old-file" }));
  expect(onChange).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Add invoice attachments")).toBeDisabled();
  await act(async () => finishNew({ ...file, attachment_id: "new-file" }));
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange.mock.calls[0][0]([])).toEqual([{ private_draft_id: "private-b", private_attachment_id: "new-file" }]);
  expect(screen.getByLabelText("Add invoice attachments")).toBeEnabled();
});

test("file picker explains supported originals and refuses more than twenty selected files before preservation", async () => {
  mount(); await fill();
  const input = screen.getByLabelText("Add invoice attachments");
  expect(input).toHaveAttribute("accept", "application/pdf,image/jpeg,image/png,image/webp,image/heic");
  expect(screen.getByText("PDF, JPEG, PNG, WebP or HEIC; up to 20 files, 20 MiB each.")).toBeInTheDocument();
  await userEvent.upload(input, Array.from({ length: 21 }, (_, i) => new File(["test"], `Receipt-${i}.pdf`, { type: "application/pdf" })));
  expect(await screen.findByText("An invoice can include up to 20 attachments.")).toBeInTheDocument();
  expect(privateState.preserve).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

// FF-39-R013: a recovered reference whose file is gone stays selected and pending.
test.each([
  ["no file is preserved for it", () => { files = []; }],
  ["it belongs to another private recovery", () => { files = [file]; privateState.draftId = "private-other"; }],
])("a selected file that is unavailable because %s is flagged and kept, never silently dropped", (_label, arrange) => {
  arrange();
  const onChange = jest.fn();
  render(<InvoiceDraftAttachments selected={refs} onChange={onChange} onStatus={jest.fn()} disabled={false} />);
  expect(screen.getByRole("alert")).toHaveTextContent("A selected file is unavailable");
  expect(onChange).not.toHaveBeenCalled();
});
