// FF-31-R008: removing a horse document asks first and says what removing really does.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner", barn_id: "barn", role: "horse_owner" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null }) }));
import { api } from "../lib/api";
import { toast } from "sonner";
import HorseDocumentsSection from "./HorseDocumentsSection";
import { DOCUMENT_REMOVAL_NOTICE } from "../lib/documentRemoval";

const doc = { id: "hdoc_1", kind: "coggins_eia", kind_label: "Coggins / EIA result", title: "Coggins 2026", status: "uploaded", uploaded_by_role: "owner" };
const listing = { data: { items: [doc], kinds: ["coggins_eia"], kind_labels: { coggins_eia: "Coggins / EIA result" }, viewer: "owner", can_upload: true, can_archive: true } };

beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue(listing); });

const openConfirm = async () => {
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  return screen.getByTestId("horse-documents-remove-confirm");
};

test("Remove asks first, names the document and says what removing does; nothing is removed yet", async () => {
  const panel = await openConfirm();
  expect(api.delete).not.toHaveBeenCalled();
  expect(panel).toHaveTextContent("Remove “Coggins 2026”?");
  for (const line of DOCUMENT_REMOVAL_NOTICE) expect(panel).toHaveTextContent(line);
  expect(panel).toHaveTextContent("at least 30 days");
  expect(panel).toHaveTextContent("up to 15 minutes");
  expect(panel).not.toHaveTextContent(/permanently|cannot be recovered|deleted immediately/i);
  expect(document.activeElement).toBe(screen.getByText("Remove “Coggins 2026”?"));
});

test("Keep it closes the question and removes nothing", async () => {
  await openConfirm();
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-cancel"));
  expect(screen.queryByTestId("horse-documents-remove-confirm")).toBeNull();
  expect(api.delete).not.toHaveBeenCalled();
});

test("confirming removes it once and the notice says it no longer appears", async () => {
  api.delete.mockResolvedValue({ data: {} });
  await openConfirm();
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Removed. This document no longer appears in EquineSync."));
  expect(api.delete).toHaveBeenCalledTimes(1);
  expect(api.delete.mock.calls[0][0]).toBe("/horses/h1/documents/hdoc_1");
  expect(screen.queryByTestId("horse-documents-remove-confirm")).toBeNull();
});

test("a refused removal keeps the question open and never reports success", async () => {
  api.delete.mockRejectedValue({ response: { data: { detail: "Only the horse's owner can remove a horse document." } } });
  await openConfirm();
  const confirm = screen.getByTestId("horse-documents-remove-confirm-confirm");
  confirm.focus();                 // a real click focuses the button; fireEvent.click does not
  fireEvent.click(confirm);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Only the horse's owner can remove a horse document."));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByTestId("horse-documents-remove-confirm")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-remove-confirm-confirm")).not.toBeDisabled();
  expect(document.activeElement).toBe(screen.getByText("Remove “Coggins 2026”?"));
});

test("Keep it gives focus back to the Remove button that opened the question", async () => {
  render(<HorseDocumentsSection horseId="h1" />);
  const remove = await screen.findByTestId("horse-documents-archive-hdoc_1");
  remove.focus();
  fireEvent.click(remove);
  expect(document.activeElement).toBe(screen.getByText("Remove “Coggins 2026”?"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-cancel"));
  expect(document.activeElement).toBe(remove);
});

test("after a removal focus moves to the documents section, and the buttons are off while it runs", async () => {
  let finish;
  api.delete.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  await openConfirm();
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));
  expect(screen.getByTestId("horse-documents-remove-confirm-confirm")).toBeDisabled();
  expect(screen.getByTestId("horse-documents-remove-confirm-cancel")).toBeDisabled();
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));
  expect(api.delete).toHaveBeenCalledTimes(1);
  finish({ data: {} });
  await waitFor(() => expect(screen.queryByTestId("horse-documents-remove-confirm")).toBeNull());
  expect(document.activeElement).toBe(screen.getByTestId("horse-documents"));
});

test("an untitled document is named as its row names it", async () => {
  api.get.mockResolvedValue({ data: { ...listing.data, items: [{ ...doc, title: "", filename: "scan_0001.pdf" }] } });
  const panel = await openConfirm();
  expect(panel).toHaveTextContent("Remove “Coggins / EIA result”?");
});
