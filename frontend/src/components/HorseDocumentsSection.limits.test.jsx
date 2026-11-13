// FF-31-R012: the upload says what it accepts, refuses anything else before the file is kept,
// and every row button names its document.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"author",barn_id:"barn",role:"barn_manager"}})}));
jest.mock("../hooks/useProtectedDraft",()=>({__esModule:true,default:()=>({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)})}));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>{const React=require("react");const [files,setFiles]=React.useState([]);return {files,ready:true,busy:false,draftId:"private-draft",sync:async()=>true,clearDisplay:()=>setFiles([]),preserve:async file=>{const value={attachment_id:"private-file",name:file.name,state:"ready"};setFiles([value]);return value;}};}}));
import { api } from "../lib/api";

import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = { id: "hdoc_1", kind: "coggins_eia", kind_label: "Coggins / EIA result", title: "Coggins 2026", status: "uploaded",
              issued_at: "2026-08-01", expires_at: "2027-08-01", issuer: "State Lab", uploaded_by_role: "owner" };
const listing = (over = {}) => ({ data: { items: [doc], kinds: ["coggins_eia", "cvi", "vaccination_certificate"],
  kind_labels: { coggins_eia: "Coggins / EIA result", cvi: "Certificate of veterinary inspection", vaccination_certificate: "Vaccination certificate" },
  viewer: "owner", can_upload: true, can_archive: true, ...over } });

import { toast } from "sonner";

test("the file input is named with what it accepts, and the hint is shown", async () => {
  api.get.mockResolvedValue(listing());
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-row-hdoc_1");
  expect(screen.getByLabelText("Document file (PDF, JPEG or PNG, up to 20 MB)")).toBe(screen.getByTestId("horse-documents-file"));
  expect(screen.getByTestId("horse-documents-file-hint")).toHaveTextContent("PDF, JPEG or PNG, up to 20 MB");
});

test("a file the server would refuse is refused before it is kept, in the server's words", async () => {
  api.get.mockResolvedValue(listing({ items: [] }));
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-empty");
  fireEvent.change(screen.getByTestId("horse-documents-file"), { target: { files: [new File(["x"], "photo.webp", { type: "image/webp" })] } });
  expect(toast.error).toHaveBeenCalledWith("This file type is not accepted here. Use a PDF, JPEG or PNG file.");
  expect(screen.queryByTestId("horse-documents-held-files")).toBeNull();
  const big = new File(["%PDF"], "scan.pdf", { type: "application/pdf" });
  Object.defineProperty(big, "size", { value: 25 * 1024 * 1024 });
  fireEvent.change(screen.getByTestId("horse-documents-file"), { target: { files: [big] } });
  expect(toast.error).toHaveBeenCalledWith("This file is 25 MB; files here can be up to 20 MB.");
  expect(screen.queryByTestId("horse-documents-held-files")).toBeNull();
});

test("each row button names the document it acts on", async () => {
  api.get.mockResolvedValue(listing());
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-row-hdoc_1");
  for (const name of ["Open Coggins 2026", "Share link to Coggins 2026", "Remove Coggins 2026"]) {
    expect(screen.getByRole("button", { name })).toBeInTheDocument();
  }
});

test("FF-31-R004: a row shows what was stored and when, and the issue date as entered", async () => {
  api.get.mockResolvedValue(listing({ items: [{ ...doc, filename: "coggins-2026.pdf", mime_type: "image/jpeg", byte_size: 2048,
                                               uploaded_at: "2026-08-02T10:00:00Z" }] }));
  render(<HorseDocumentsSection horseId="h1" />);
  const row = await screen.findByTestId("horse-documents-row-hdoc_1");
  expect(screen.getByTestId("horse-documents-stored-hdoc_1")).toHaveTextContent("coggins-2026.pdf · JPEG · 2 KB · received 2026-08-02T10:00:00Z");
  expect(row).toHaveTextContent("issued 2026-08-01 (as entered)");
});

test("FD11: a document whose filename is withheld saves under the name the server gives it", async () => {
  const withheld = { ...doc, filename: null, uploaded_at: "2026-08-02T10:00:00Z" };
  api.get.mockImplementation(async (url) => url.endsWith("/download")
    ? { data: new Blob(["%PDF"], { type: "application/pdf" }),
        headers: { "content-disposition": "attachment; filename*=UTF-8''Coggins-EIA-result-2026-08-02.pdf" } }
    : listing({ items: [withheld] }));
  const saved = [];
  const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () { saved.push(this.download); });
  const create = URL.createObjectURL, revoke = URL.revokeObjectURL;
  URL.createObjectURL = jest.fn(() => "blob:doc");
  URL.revokeObjectURL = jest.fn();
  try {
    render(<HorseDocumentsSection horseId="h1" />);
    fireEvent.click(await screen.findByTestId("horse-documents-open-hdoc_1"));
    await waitFor(() => expect(saved).toEqual(["Coggins-EIA-result-2026-08-02.pdf"]));
  } finally {
    click.mockRestore(); URL.createObjectURL = create; URL.revokeObjectURL = revoke;
  }
});
