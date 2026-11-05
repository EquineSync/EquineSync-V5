// FF-10-R007 slice 3: review state on the document list, accepting, and the upload dates. The API says what shows.
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { toast } from "sonner";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"author",barn_id:"barn",role:"barn_manager"}})}));
jest.mock("../hooks/useProtectedDraft",()=>({__esModule:true,default:()=>({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)})}));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>{const React=require("react");const [files,setFiles]=React.useState([]);return {files,ready:true,busy:false,draftId:"private-draft",sync:async()=>true,clearDisplay:()=>setFiles([]),preserve:async file=>{const value={attachment_id:"private-file",name:file.name,state:"ready"};setFiles([value]);return value;}};}}));
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = (over = {}) => ({ id: "d1", kind: "coggins_eia", kind_label: "Coggins / EIA", title: "Coggins 2026", status: "uploaded", expires_at: "2026-10-01", expiry_state: "expiring_soon", ...over });
const listing = (over = {}) => ({ data: { items: [doc()], kinds: ["coggins_eia", "cvi"], kind_labels: { coggins_eia: "Coggins / EIA", cvi: "CVI" }, viewer: "facility",
  can_upload: false, can_archive: false, can_request: true, can_decline: true, can_revoke: true, can_correct: false,
  requests: [{ id: "r1", kind: "cvi", kind_label: "CVI", status: "open", due_date: "2026-10-05", note: "Needed for the show" }],
  history: [{ id: "d0", kind_label: "Coggins / EIA", title: "Coggins 2025", status: "superseded", superseded_at: "2026-09-01" }], ...over } });


const flagged = (over) => listing({ review_required: true, can_review: true, requests: [], history: [], ...over });
const reviewed = { state: "accepted", reviewed_by_name: "Ada", reviewed_at: "2026-11-02", version: { uploaded_at: "t", sha256: "s" } };
const row = (over) => doc({ uploaded_at: "2026-11-01T00:00:00Z", sha256: "abc", issued_at: "2026-10-01", expires_at: "2027-10-01", review: { state: "awaiting" }, ...over });
const completed = async (path, body) => ({ data: { state: "completed", request_id: body.request_id, adapter: path.split("/")[2], action: path.split("/")[3], result: { id: "d1", review: "accepted" } } });

test("with review off nothing about it shows and the upload form sends no expiry", async () => {
  api.get.mockResolvedValue(listing({ can_upload: true, requests: [] }));
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-row-d1");
  expect(screen.queryByTestId("horse-documents-review-d1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-accept-d1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-expiry-unknown")).not.toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-issued")).not.toBeRequired();
  expect(screen.getByTestId("horse-documents-row-d1")).not.toHaveTextContent("not given");
});

test("each document says where it stands, and the server decides who accepts", async () => {
  api.get.mockResolvedValue(flagged({ can_review: false, items: [row(), row({ id: "d2", review: reviewed }), row({ id: "d3", review: null, issued_at: null, expires_at: null }),
    row({ id: "d4", expires_at: null, expiry: "unknown" }), row({ id: "d5", status: "declined", decline_reason: "x" })] }));
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-review-d1")).toHaveTextContent("Awaiting review");
  expect(screen.getByTestId("horse-documents-review-d2")).toHaveTextContent("Reviewed by Ada on 2026-11-02");
  expect(screen.getByTestId("horse-documents-review-d3")).toHaveTextContent("Not reviewed");
  expect(screen.getByTestId("horse-documents-row-d3")).toHaveTextContent("issue date not given");
  expect(screen.getByTestId("horse-documents-row-d3")).toHaveTextContent("expiry not given");
  expect(screen.getByTestId("horse-documents-row-d4")).toHaveTextContent("expiry unknown");
  expect(screen.queryByTestId("horse-documents-review-d5")).not.toBeInTheDocument();    // its status says it
  expect(screen.queryByTestId("horse-documents-accept-d1")).not.toBeInTheDocument();    // can_review is false
});

test("a reviewer accepts the version they read; an accepted document offers no accept", async () => {
  api.get.mockResolvedValue(flagged({ items: [row(), row({ id: "d2", review: reviewed }), row({ id: "d3", review: null, sha256: null })] }));
  api.post.mockImplementation(completed);
  render(<HorseDocumentsSection horseId="h1" />);
  const accept = await screen.findByTestId("horse-documents-accept-d1");
  expect(screen.queryByTestId("horse-documents-accept-d2")).not.toBeInTheDocument();
  await waitFor(() => expect(accept).not.toBeDisabled());
  fireEvent.click(accept);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/document_editor_review/accept", expect.objectContaining({
    data: { document_id: "d1", uploaded_at: "2026-11-01T00:00:00Z", sha256: "abc" } }), expect.anything()));
  await waitFor(() => expect(screen.getByTestId("horse-documents-accept-d3")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("horse-documents-accept-d3"));   // from before the lane: accepted from its row
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/document_editor_review/accept", expect.objectContaining({
    data: expect.objectContaining({ document_id: "d3", sha256: null }) }), expect.anything()));
});

test("each attempt is its own request", async () => {
  api.get.mockResolvedValue(flagged({ items: [row()] }));
  api.post.mockImplementation(async (path, body) => ({ data: { state: "completed", request_id: body.request_id, result: { id: "d1", review: "changed" } } }));
  render(<HorseDocumentsSection horseId="h1" />);
  for (const attempt of [1, 2]) {
    const accept = await screen.findByTestId("horse-documents-accept-d1");
    await waitFor(() => expect(accept).not.toBeDisabled());
    fireEvent.click(accept);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(attempt));
  }
  const [first, second] = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(first).not.toEqual(second);
});

test("an answer it cannot read says so, and does not say the document changed", async () => {
  api.get.mockResolvedValue(flagged({ items: [row()] }));
  api.post.mockResolvedValue({ data: { state: "pending" } });
  render(<HorseDocumentsSection horseId="h1" />);
  const accept = await screen.findByTestId("horse-documents-accept-d1");
  await waitFor(() => expect(accept).not.toBeDisabled());
  fireEvent.click(accept);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This could not be confirmed. Check the document below."));
});

test("a reply that arrives after the section has gone says nothing and reads nothing", async () => {
  api.get.mockResolvedValue(flagged({ items: [row()] }));
  let reply;
  api.post.mockImplementation(() => new Promise((resolve) => { reply = resolve; }));
  const { unmount } = render(<HorseDocumentsSection horseId="h1" />);
  const accept = await screen.findByTestId("horse-documents-accept-d1");
  await waitFor(() => expect(accept).not.toBeDisabled());
  fireEvent.click(accept);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  unmount();
  const reads = api.get.mock.calls.length;
  toast.success.mockClear();
  await act(async () => { reply({ data: { state: "completed", result: { id: "d1", review: "accepted" } } }); });
  expect(toast.success).not.toHaveBeenCalled();
  expect(api.get.mock.calls.length).toBe(reads);
});

test("with review on, an upload needs its dates and can say the expiry is unknown", async () => {
  api.get.mockResolvedValue(flagged({ can_review: false, can_upload: true, items: [] }));
  render(<HorseDocumentsSection horseId="h1" />);
  const issued = await screen.findByTestId("horse-documents-issued");
  expect(issued).toBeRequired();
  const unknown = screen.getByTestId("horse-documents-expiry-unknown");
  fireEvent.change(screen.getByTestId("horse-documents-expires"), { target: { value: "2027-01-01" } });
  fireEvent.click(unknown);
  expect(unknown).toBeChecked();
  expect(screen.getByTestId("horse-documents-expires")).toBeDisabled();
  expect(screen.getByTestId("horse-documents-expires")).toHaveValue("");   // never both
});

const chooseFile = async () => {
  fireEvent.change(await screen.findByTestId("horse-documents-file"), { target: { files: [new File(["%PDF"], "coggins.pdf", { type: "application/pdf" })] } });
  await screen.findByText(/coggins.pdf/);
};
const attached = () => api.post.mock.calls.find(([path]) => path === "/editor-commands/document_editor_upload/attach")?.[1]?.data;

test("with review off the attach carries no expiry field, which the server would refuse", async () => {
  api.get.mockResolvedValue(listing({ can_upload: true, requests: [], items: [] }));
  api.post.mockImplementation(completed);
  render(<HorseDocumentsSection horseId="h1" />);
  await chooseFile();
  fireEvent.click(screen.getByTestId("horse-documents-upload"));
  await waitFor(() => expect(attached()).toBeTruthy());
  expect(attached()).not.toHaveProperty("expiry");
});

test("with review on the attach states the expiry is unknown, and dates are asked for first", async () => {
  const { toast } = require("sonner");
  api.get.mockResolvedValue(flagged({ can_review: false, can_upload: true, items: [] }));
  api.post.mockImplementation(completed);
  render(<HorseDocumentsSection horseId="h1" />);
  await chooseFile();
  fireEvent.submit(screen.getByTestId("horse-documents-form"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Give the date the document was issued."));
  fireEvent.change(screen.getByTestId("horse-documents-issued"), { target: { value: "2026-10-01" } });
  fireEvent.submit(screen.getByTestId("horse-documents-form"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Give the expiry date, or say the expiry is unknown."));
  expect(attached()).toBeUndefined();
  fireEvent.click(screen.getByTestId("horse-documents-expiry-unknown"));
  fireEvent.click(screen.getByTestId("horse-documents-upload"));
  await waitFor(() => expect(attached()).toBeTruthy());
  expect(attached()).toEqual(expect.objectContaining({ issued_at: "2026-10-01", expires_at: "", expiry: "unknown" }));
});

test("a link to the section lands on it once it has loaded", async () => {
  const scroll = jest.fn();
  window.location.hash = "#staff-horse-documents";   // the queue's link
  Element.prototype.scrollIntoView = scroll;
  api.get.mockResolvedValue(listing({ requests: [] }));
  render(<HorseDocumentsSection horseId="h1" testid="staff-horse-documents" />);
  await screen.findByTestId("staff-horse-documents-row-d1");
  await waitFor(() => expect(scroll).toHaveBeenCalled());
  window.location.hash = "";
  delete Element.prototype.scrollIntoView;
});
