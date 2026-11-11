// FF-07-R002: a lease awaiting its signed agreement says so; barn management uploads the signed copy and
// confirms it; once in effect the panel shows how the agreement was signed and opens the copy.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn().mockResolvedValue(undefined) }));
let mockUser = { id: "mgr-1", role: "barn_manager" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           guardLeave: (action) => action() };
});

import { toast } from "sonner";
import { api } from "../lib/api";
import { putToIntent } from "../lib/uploads";
import LeaseeGrantsPanel from "./LeaseeGrantsPanel";

const awaiting = { id: "hag_1", status: "pending", awaiting_agreement: true, agreement: null, granted_by_role: "owner",
                   granted_by_user_id: "owner-1", grantee: { full_name: "Lee", role: "horse_owner" },
                   created_at: "2026-11-03", history: [] };
const started = { ...awaiting, status: "active", awaiting_agreement: false,
                  agreement: { kind: "signed_copy", in_effect_at: "2026-11-03T09:00:00Z", document_id: "copy-1" } };

function listing(items, viewerRole) {
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1/leasee-grants") return Promise.resolve({ data: { items, viewer_role: viewerRole,
      can_mark_agreement: viewerRole === "barn_manager" } });
    if (url === "/horses/h1/leasee-grants/hag_1/signed-copy") return Promise.resolve({ data: { url: "https://r2.example/get/x?sig=1" } });
    return Promise.resolve({ data: {} });
  });
}

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); toast.success.mockReset(); });

test("management sees the awaiting lease and puts the signed copy in effect", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager" };
  listing([awaiting], "barn_manager");
  api.post.mockImplementation((url) => {
    if (url.endsWith("/signed-copy")) return Promise.resolve({ data: { copy: { id: "copy-1" }, upload: { upload_url: "stub", upload_method: "PUT" } } });
    return Promise.resolve({ data: { grant: started } });
  });
  render(<LeaseeGrantsPanel horseId="h1" />);
  expect(await screen.findByTestId("leasee-grant-awaiting-hag_1")).toHaveTextContent("Awaiting the signed lease agreement");
  expect(screen.getByText("awaiting agreement")).toBeInTheDocument();
  const file = new File(["%PDF"], "lease.pdf", { type: "application/pdf" });
  await userEvent.upload(screen.getByTestId("leasee-grant-upload-hag_1"), file);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/leasee-grants/hag_1/signed-copy/copy-1/confirm", { byte_size: file.size }));
  expect(api.post).toHaveBeenCalledWith("/horses/h1/leasee-grants/hag_1/signed-copy",
                                        { filename: "lease.pdf", mime_type: "application/pdf", byte_size: file.size });
  expect(putToIntent).toHaveBeenCalled();
  expect(toast.success).toHaveBeenCalledWith("Signed lease in effect; the lease has started.");
});

test("the owner sees no upload, and a started lease shows its agreement and opens the copy", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([awaiting], "owner");
  const { unmount } = render(<LeaseeGrantsPanel horseId="h1" />);
  await screen.findByTestId("leasee-grant-awaiting-hag_1");
  expect(screen.queryByTestId("leasee-grant-upload-hag_1")).not.toBeInTheDocument();
  unmount();
  listing([started], "owner");
  const open = jest.spyOn(window, "open").mockImplementation(() => null);
  render(<LeaseeGrantsPanel horseId="h1" />);
  expect(await screen.findByTestId("leasee-grant-agreement-hag_1")).toHaveTextContent("signed copy");
  await userEvent.click(screen.getByTestId("leasee-grant-signed-copy-hag_1"));
  await waitFor(() => expect(open).toHaveBeenCalledWith("https://r2.example/get/x?sig=1", "_blank", "noopener,noreferrer"));
  open.mockRestore();
});

test("FF-31-R012: the upload says what it accepts and refuses another type before any request", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager" };
  listing([awaiting], "barn_manager");
  render(<LeaseeGrantsPanel horseId="h1" />);
  const input = await screen.findByLabelText("Upload the signed lease (PDF, JPEG or PNG, up to 20 MB)");
  expect(input).toBe(screen.getByTestId("leasee-grant-upload-hag_1"));
  fireEvent.change(input, { target: { files: [new File(["x"], "lease.webp", { type: "image/webp" })] } });
  expect(toast.error).toHaveBeenCalledWith("This file type is not accepted here. Use a PDF, JPEG or PNG file.");
  expect(api.post).not.toHaveBeenCalled();
});

test("FF-31-R012: a signed lease the browser gives no type is sent with the type its name says", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager" };
  listing([awaiting], "barn_manager");
  api.post.mockImplementation((url) => {
    if (url.endsWith("/signed-copy")) return Promise.resolve({ data: { copy: { id: "copy-1" }, upload: { upload_url: "stub", upload_method: "PUT" } } });
    return Promise.resolve({ data: { grant: started } });
  });
  render(<LeaseeGrantsPanel horseId="h1" />);
  const input = await screen.findByTestId("leasee-grant-upload-hag_1");
  const scanned = new File(["%PDF"], "lease.pdf", { type: "" });
  fireEvent.change(input, { target: { files: [scanned] } });
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/leasee-grants/hag_1/signed-copy",
                                                            { filename: "lease.pdf", mime_type: "application/pdf", byte_size: scanned.size }));
  api.post.mockReset();
  fireEvent.change(input, { target: { files: [new File(["x"], "scan", { type: "" })] } });
  expect(toast.error).toHaveBeenCalledWith("This file type is not accepted here. Use a PDF, JPEG or PNG file.");
  expect(api.post).not.toHaveBeenCalled();
});
