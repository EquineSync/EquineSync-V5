// G1 A9: the section renders what the API permits and drives the
// intent → PUT → confirm flow without sending bytes through the API.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import { api } from "../lib/api";
import { putToIntent, sha256Hex } from "../lib/uploads";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = { id: "hdoc_1", kind: "coggins_eia", kind_label: "Coggins / EIA result", title: "Coggins 2026", status: "uploaded",
              issued_at: "2026-08-01", expires_at: "2027-08-01", issuer: "State Lab", uploaded_by_role: "owner" };
const listing = (over = {}) => ({ data: { items: [doc], kinds: ["coggins_eia", "cvi", "vaccination_certificate"],
  kind_labels: { coggins_eia: "Coggins / EIA result", cvi: "Certificate of veterinary inspection", vaccination_certificate: "Vaccination certificate" },
  viewer: "owner", can_upload: true, can_archive: true, ...over } });

test("the owner sees the form, the list and the remove action", async () => {
  api.get.mockResolvedValue(listing());
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-row-hdoc_1")).toHaveTextContent("Coggins 2026");
  expect(screen.getByTestId("horse-documents-form")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-archive-hdoc_1")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents")).toHaveAttribute("data-viewer", "owner");
});

test("the facility sees the list without the form or remove; a provider gets the form but not remove", async () => {
  api.get.mockResolvedValueOnce(listing({ viewer: "facility", can_upload: false, can_archive: false }));
  const { unmount } = render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-row-hdoc_1");
  expect(screen.queryByTestId("horse-documents-form")).toBeNull();
  expect(screen.queryByTestId("horse-documents-archive-hdoc_1")).toBeNull();
  expect(screen.getByTestId("horse-documents-open-hdoc_1")).toBeInTheDocument();
  unmount();
  api.get.mockResolvedValueOnce(listing({ viewer: "provider", can_upload: true, can_archive: false }));
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-form");
  expect(screen.queryByTestId("horse-documents-archive-hdoc_1")).toBeNull();
});

test("adding a file mints an intent, PUTs to storage, confirms with size and digest, then reloads", async () => {
  // CRA resets mock implementations before each test, so set them here.
  sha256Hex.mockResolvedValue("b".repeat(64)); putToIntent.mockResolvedValue(undefined);
  api.get.mockResolvedValue(listing({ items: [] }));
  api.post.mockResolvedValueOnce({ data: { document: { id: "hdoc_2", horse_name: "Paper" }, upload: { upload_url: "https://r2/put", upload_method: "PUT", mime_type: "application/pdf" } } })
          .mockResolvedValueOnce({ data: { id: "hdoc_2", status: "uploaded" } });
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-empty");
  const file = new File(["%PDF"], "coggins.pdf", { type: "application/pdf" });
  fireEvent.change(screen.getByTestId("horse-documents-file"), { target: { files: [file] } });
  fireEvent.change(screen.getByTestId("horse-documents-issuer"), { target: { value: "State Lab" } });
  fireEvent.click(screen.getByTestId("horse-documents-upload"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[0][0]).toBe("/horses/h1/documents/upload-intent");
  expect(api.post.mock.calls[0][1]).toMatchObject({ kind: "coggins_eia", filename: "coggins.pdf", mime_type: "application/pdf", issuer: "State Lab" });
  expect(putToIntent).toHaveBeenCalled();
  expect(api.post.mock.calls[1][0]).toBe("/horses/h1/documents/hdoc_2/confirm");
  expect(api.post.mock.calls[1][1]).toMatchObject({ sha256: "b".repeat(64), byte_size: file.size });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a 404 from the API renders nothing (the viewer may not see this horse)", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  const { container } = render(<HorseDocumentsSection horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector('[data-testid="horse-documents"]')).toBeNull();
});
