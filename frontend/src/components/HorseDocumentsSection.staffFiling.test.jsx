// D-V11 staff filing (founder, 7 Nov 2026): who filed a document, in which role and barn, is never hidden from the owner,
// and barn staff correct only what barn staff filed.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"author",barn_id:"barn",role:"barn_manager"}})}));
jest.mock("../hooks/useProtectedDraft",()=>({__esModule:true,default:()=>({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)})}));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>{const React=require("react");const [files,setFiles]=React.useState([]);return {files,ready:true,busy:false,draftId:"private-draft",sync:async()=>true,clearDisplay:()=>setFiles([]),preserve:async file=>{const value={attachment_id:"private-file",name:file.name,state:"ready"};setFiles([value]);return value;}};}}));
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = (over = {}) => ({ id: "d1", kind: "coggins_eia", kind_label: "Coggins / EIA", title: "Coggins 2026", status: "uploaded",
  issuer: "Dr. Ines Calder, DVM", issuer_entry: "typed", ...over });
const staffFiled = { uploaded_by_role: "facility", uploaded_by_name: "Sam Staff", uploaded_by_barn_name: "Willow Barn" };
const listing = (over = {}) => ({ data: { items: [], kinds: ["coggins_eia", "cvi"], kind_labels: { coggins_eia: "Coggins / EIA", cvi: "CVI" },
  viewer: "owner", can_upload: true, can_archive: true, can_request: false, can_decline: false, can_revoke: true, can_correct: true,
  requests: [], history: [], ...over } });

test("the owner sees who filed each document, in which role and barn, in the list and in its history", async () => {
  api.get.mockResolvedValue(listing({
    items: [doc({ id: "staff", ...staffFiled }), doc({ id: "prov", uploaded_by_role: "provider", uploaded_by_name: "Pat Farrier" }),
            doc({ id: "mine", uploaded_by_role: "owner", uploaded_by_name: "Olive Owner", issuer: null, issuer_entry: null })],
    history: [doc({ id: "old", status: "superseded", superseded_at: "2026-11-01", ...staffFiled })] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-row-staff")).toHaveTextContent("Dr. Ines Calder, DVM (as typed)");
  expect(screen.getByTestId("horse-documents-row-staff")).toHaveTextContent("filed by Sam Staff (barn staff, Willow Barn)");
  expect(screen.getByTestId("horse-documents-row-prov")).toHaveTextContent("added by Pat Farrier");
  expect(screen.getByTestId("horse-documents-row-mine")).not.toHaveTextContent(/added by|filed by/);
  expect(screen.getByTestId("horse-documents-history-old")).toHaveTextContent("Coggins 2026 · Dr. Ines Calder, DVM (as typed) · filed by Sam Staff (barn staff, Willow Barn) · replaced by a correction on 2026-11-01");
  // the owner corrects any of their horse's documents, as before
  ["staff", "prov", "mine"].forEach((id) => expect(screen.getByTestId(`horse-documents-correct-${id}`)).toBeInTheDocument());
});

test("a filer with no name or barn on record still reads as barn staff", async () => {
  api.get.mockResolvedValue(listing({ items: [doc({ uploaded_by_role: "facility" })] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-row-d1")).toHaveTextContent("filed by barn staff (barn staff)");
});

test("barn staff may file, and are offered Correct only on what barn staff filed", async () => {
  api.get.mockResolvedValue(listing({ viewer: "facility", can_archive: false, can_request: true, can_decline: true, can_correct_staff_filed_only: true,
    items: [doc({ id: "staff", ...staffFiled, staff_may_correct: true }), doc({ id: "moved", ...staffFiled, staff_may_correct: false }),
            doc({ id: "owners", uploaded_by_role: "owner", staff_may_correct: false }), doc({ id: "prov", uploaded_by_role: "provider", staff_may_correct: false })] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-correct-staff")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-correct-moved")).toBeNull();   // another barn's staff filed it before the move
  expect(screen.queryByTestId("horse-documents-correct-owners")).toBeNull();
  expect(screen.queryByTestId("horse-documents-correct-prov")).toBeNull();
  expect(screen.getByTestId("horse-documents-kind")).toBeInTheDocument();   // the upload form is there
  expect(screen.queryByTestId("horse-documents-archive-staff")).toBeNull();
});

test("the person who filed a document is offered neither accept nor decline on it; others are (lead, 7 Nov)", async () => {
  api.get.mockResolvedValue(listing({ viewer: "facility", can_archive: false, can_request: true, can_decline: true, can_correct: false,
    review_required: true, can_review: true,
    items: [doc({ id: "mine", ...staffFiled, filed_by_viewer: true, review: { state: "awaiting" } }),
            doc({ id: "theirs", uploaded_by_role: "owner", review: { state: "awaiting" } })] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-accept-theirs")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-decline-theirs")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-accept-mine")).toBeNull();
  expect(screen.queryByTestId("horse-documents-decline-mine")).toBeNull();
  expect(screen.getByTestId("horse-documents-row-mine")).toHaveTextContent("filed by Sam Staff");   // still shown, only not reviewable
});
