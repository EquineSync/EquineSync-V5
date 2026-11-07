// G1 A9: the section renders what the API permits and drives the
// protected original bytes → explicit registered attachment command.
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

test("selected original file stays private until explicit attach and reload",async()=>{
  api.get.mockResolvedValue(listing({items:[]}));
  api.post.mockImplementation(async(path,body)=>({data:{state:"completed",request_id:body.request_id,adapter:"document_editor_upload",action:"attach",result:{id:"hdoc_2",status:"uploaded"}}}));
  render(<HorseDocumentsSection horseId="h1"/>);await screen.findByTestId("horse-documents-empty");
  fireEvent.change(screen.getByTestId("horse-documents-file"),{target:{files:[new File(["%PDF"],"coggins.pdf",{type:"application/pdf"})]}});
  await screen.findByText(/coggins.pdf/);expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("horse-documents-issuer"),{target:{value:"State Lab"}});
  fireEvent.click(screen.getByTestId("horse-documents-upload"));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/editor-commands/document_editor_upload/attach",expect.objectContaining({data:expect.objectContaining({kind:"coggins_eia",issuer:"State Lab",private_draft_id:"private-draft",private_attachment_id:"private-file"})}),expect.objectContaining({_expectedUser:"author",_expectedBarn:"barn"})));
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
});

test("a minor named on the horse opens a document and is offered no write and no share link", async () => {
  api.get.mockResolvedValueOnce(listing({ viewer: "minor_owner", can_upload: false, can_archive: false, can_revoke: false,
    can_correct: false, requests: [{ id: "req1", status: "open", kind: "cvi" }] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-open-hdoc_1")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-share-hdoc_1")).toBeNull();
  expect(screen.getByText("The barn asked for")).toBeInTheDocument();
});

test("a 404 from the API renders nothing (the viewer may not see this horse)", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  const { container } = render(<HorseDocumentsSection horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector('[data-testid="horse-documents"]')).toBeNull();
});

test("the form says which file Add will use, since the file picker clears itself", async () => {
  api.get.mockResolvedValue(listing());
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.change(await screen.findByTestId("horse-documents-file"),{target:{files:[new File(["%PDF"],"coggins.pdf",{type:"application/pdf"})]}});
  expect(await screen.findByTestId("horse-documents-file-to-add")).toHaveTextContent("Add will use this file");
  expect(screen.getByTestId("horse-documents-held-files")).toHaveTextContent("coggins.pdf");
  expect(screen.queryByRole("button",{name:"Use this file"})).toBeNull();
});

describe("arriving from an AI draft that asked for the vet's name", () => {
  const job = { job: { certificate_answer: { veterinarian_name: "Dr. Pell" }, draft_result: { care_evidence: { certificate: { type: "health_certificate" } } } } };
  afterEach(() => window.history.pushState({}, "", "/"));

  test("the form takes the typed name and the certificate's kind, once", async () => {
    window.history.pushState({}, "", "/owner/horses/h1?certificate_job=job%2F1");
    api.get.mockReset();
    api.get.mockImplementation((url) => Promise.resolve(url.startsWith("/ai/") ? { data: job } : listing()));
    render(<HorseDocumentsSection horseId="h1" />);
    await waitFor(() => expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell"));
    expect(screen.getByTestId("horse-documents-kind")).toHaveValue("cvi");
    expect(api.get.mock.calls.filter(([url]) => url === "/ai/draft-jobs/job%2F1")).toHaveLength(1);
  });

  test("someone who can't add a document never reads the draft", async () => {
    window.history.pushState({}, "", "/owner/horses/h1?certificate_job=job1");
    api.get.mockReset();
    api.get.mockResolvedValue(listing({ viewer: "facility", can_upload: false, can_archive: false }));
    render(<HorseDocumentsSection horseId="h1" />);
    await screen.findByTestId("horse-documents-row-hdoc_1");
    expect(api.get.mock.calls.some(([url]) => url.startsWith("/ai/"))).toBe(false);
  });

  test("a draft that can't be read leaves the form to type in, and says so", async () => {
    const { toast } = require("sonner");
    window.history.pushState({}, "", "/owner/horses/h1?certificate_job=job1");
    api.get.mockReset();
    api.get.mockImplementation((url) => (url.startsWith("/ai/") ? Promise.reject(new Error("gone")) : Promise.resolve(listing())));
    render(<HorseDocumentsSection horseId="h1" />);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Type it here")));
    expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("");
  });
});

test("a typed issuer says so on the row", async () => {
  api.get.mockReset();
  api.get.mockResolvedValue(listing({ items: [{ ...doc, issuer: "Dr. Pell", issuer_entry: "typed" }] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-row-hdoc_1")).toHaveTextContent("Dr. Pell (as typed)");
});
