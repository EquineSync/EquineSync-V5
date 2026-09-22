// G1 WS-E documents: requests, decline with a reason, revoke, correction, expiry badges.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = (over = {}) => ({ id: "d1", kind: "coggins_eia", kind_label: "Coggins / EIA", title: "Coggins 2026", status: "uploaded", expires_at: "2026-10-01", expiry_state: "expiring_soon", ...over });
const listing = (over = {}) => ({ data: { items: [doc()], kinds: ["coggins_eia", "cvi"], kind_labels: { coggins_eia: "Coggins / EIA", cvi: "CVI" }, viewer: "facility",
  can_upload: false, can_archive: false, can_request: true, can_decline: true, can_revoke: true, can_correct: false,
  requests: [{ id: "r1", kind: "cvi", kind_label: "CVI", status: "open", due_date: "2026-10-05", note: "Needed for the show" }],
  history: [{ id: "d0", kind_label: "Coggins / EIA", title: "Coggins 2025", status: "superseded", superseded_at: "2026-09-01" }], ...over } });

test("staff see the open request and expiry badge, decline with a reason, and ask for a document", async () => {
  api.get.mockResolvedValue(listing());
  api.post.mockResolvedValue({ data: {} });
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-request-r1")).toHaveTextContent("CVI · by 2026-10-05 · Needed for the show");
  expect(screen.getByTestId("horse-documents-expiring-d1")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-history-d0")).toHaveTextContent("replaced by a correction on 2026-09-01");
  fireEvent.click(screen.getByTestId("horse-documents-decline-d1"));
  expect(screen.getByTestId("horse-documents-reason-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("horse-documents-reason"), { target: { value: "Illegible scan" } });
  fireEvent.click(screen.getByTestId("horse-documents-reason-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/documents/d1/decline", { reason: "Illegible scan" }));
  fireEvent.change(screen.getByTestId("horse-documents-ask-kind"), { target: { value: "cvi" } });
  fireEvent.change(screen.getByTestId("horse-documents-ask-note"), { target: { value: "Before Friday" } });
  fireEvent.click(screen.getByTestId("horse-documents-ask"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/document-requests", { kind: "cvi", note: "Before Friday", due_date: undefined }));
});

test("the owner sees the declined reason, can correct with a reason, and revoke", async () => {
  api.get.mockResolvedValue(listing({ viewer: "owner", can_upload: true, can_archive: true, can_request: false, can_decline: false, can_revoke: true, can_correct: true,
    items: [doc({ status: "declined", decline_reason: "Illegible scan", declined_by_name: "Max", expiry_state: "valid" })] }));
  api.post.mockResolvedValue({ data: {} });
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-decline-reason-d1")).toHaveTextContent("Declined by Max: Illegible scan");
  expect(screen.getByTestId("horse-documents-requests")).toHaveTextContent("The barn asked for");
  fireEvent.click(screen.getByTestId("horse-documents-correct-d1"));
  expect(screen.getByTestId("horse-documents-correcting")).toHaveTextContent("Correcting Coggins 2026");
  expect(screen.getByTestId("horse-documents-kind")).toBeDisabled();
  fireEvent.click(screen.getByTestId("horse-documents-revoke-d1"));
  fireEvent.change(screen.getByTestId("horse-documents-reason"), { target: { value: "Wrong horse" } });
  fireEvent.click(screen.getByTestId("horse-documents-reason-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/documents/d1/revoke", { reason: "Wrong horse" }));
});
