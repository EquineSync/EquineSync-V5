// FF-31-R010: the export action appears only while the server offers it and
// downloads one manifest file.
import React from "react";
import { act, render, screen, fireEvent } from "@testing-library/react";
import { toast } from "sonner";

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

beforeEach(() => { jest.clearAllMocks(); global.URL.createObjectURL = jest.fn(() => "blob:manifest"); global.URL.revokeObjectURL = jest.fn(); });

test("no export action while the server does not offer it", async () => {
  api.get.mockResolvedValue(listing());
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-row-hdoc_1");
  expect(screen.queryByTestId("horse-documents-export")).toBeNull();
});

test("export downloads one manifest file and says what it holds", async () => {
  api.get.mockResolvedValueOnce(listing({ can_export: true }));
  render(<HorseDocumentsSection horseId="h1" />);
  const button = await screen.findByTestId("horse-documents-export");
  const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  api.get.mockResolvedValueOnce({ data: { horse: { id: "h1", name: "Halo Star" }, counts: { included: 2, omitted: 1 },
    included: [{ id: "a", url_ttl_minutes: 15 }, { id: "b", url_ttl_minutes: 15 }], omitted: [{ id: "c", reason: "revoked: no longer served" }] } });
  await act(async () => { fireEvent.click(button); });
  expect(api.get).toHaveBeenLastCalledWith("/horses/h1/documents/export-manifest", expect.anything());
  expect(click).toHaveBeenCalledTimes(1);
  expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
  expect(toast.success).toHaveBeenCalledWith("2 documents listed, 1 left out with reasons. Links in the file work for 15 minutes.");
  click.mockRestore();
});

test("a failed export says so", async () => {
  api.get.mockResolvedValueOnce(listing({ can_export: true }));
  render(<HorseDocumentsSection horseId="h1" />);
  const button = await screen.findByTestId("horse-documents-export");
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  await act(async () => { fireEvent.click(button); });
  expect(toast.error).toHaveBeenCalledWith("Could not export the documents.");
});
