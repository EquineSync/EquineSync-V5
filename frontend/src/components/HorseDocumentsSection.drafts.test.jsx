// FF-10-R007 slice 3, through the real draft hook: an untouched form stays clean, a refused accept leaves nothing behind.
import React from "react";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s, activeBarn: { get: () => null } }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn(), warning: jest.fn() }) }));
jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"author",barn_id:"barn",role:"barn_manager"}})}));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>({files:[],ready:true,busy:false,draftId:"p",sync:async()=>true,clearDisplay:()=>{},preserve:async()=>({})})}));
const mockSessions = [];
let mockOpen;
jest.mock("../lib/protectedDraftJournal", () => ({
  recoveryError: () => "Recovery unavailable",
  ProtectedDraftSession: class {
    constructor(options) { this.options = options; this.id = "session"; this.discard = jest.fn(async () => {}); this.write = jest.fn(async (v) => { mockSessions.log.push([this.adapter, JSON.parse(JSON.stringify(v))]); }); this.flush = jest.fn(async () => true); this.mirror = jest.fn(); this.retryMirror = jest.fn(async () => true); this.complete=jest.fn(async()=>true); mockSessions.push(this); }
    state(status,error){ this.options.onState({status,error}); }
    async open(desc) { this.adapter=desc.adapter; const result = await mockOpen(desc); if (!this.locked) { this.key = {}; this.options.onState({ status: "ready" }); } return result; }
    async seal() { this.locked = true; this.key = null; return true; }
  },
}));
mockSessions.log = [];
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const base = (over={}) => ({ data: { items: [], kinds: ["coggins_eia"], kind_labels: {}, viewer: "owner", can_upload: true, requests: [], history: [], ...over } });
const row = (over) => ({ id: "d1", kind: "coggins_eia", kind_label: "Coggins", title: "C", status: "uploaded", uploaded_at: "2026-11-01T00:00:00Z", sha256: "abc", issued_at:"2026-10-01", expires_at:"2027-10-01", review: { state: "awaiting" }, ...over });
beforeEach(() => { mockSessions.length = 0; mockSessions.log.length = 0; mockOpen = async () => ({ restored: false }); api.get.mockReset(); api.post.mockReset(); });

const uploads = () => mockSessions.log.filter(([a]) => a === "document_editor_upload");
const reviews = () => mockSessions.log.filter(([a]) => a === "document_editor_review");
const reviewer = (items) => base({ viewer: "facility", can_upload: false, can_decline: true, review_required: true, can_review: true, items });
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 30)); });
const refusal = { response: { status: 409, data: { detail: { code: "editor_command_rejected", message: "This document was already accepted." } } } };

test.each([["off", {}], ["on", { review_required: true, can_review: false }]])("with review %s an untouched form writes no draft", async (_, flags) => {
  api.get.mockResolvedValue(base(flags));
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-form");
  await settle();
  expect(uploads()).toHaveLength(0);
});

test("with review on, a returning uploader's form is open, not held in a draft conflict", async () => {
  api.get.mockResolvedValue(base({ review_required: true, can_review: false }));
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-form");
  await settle();
  expect(screen.getByTestId("horse-documents-upload")).not.toBeDisabled();
  expect(document.body.textContent).not.toMatch(/draft conflict/i);
});

test("a returning uploader's restored blank draft leaves the form open", async () => {
  api.get.mockResolvedValue(base({ review_required: true, can_review: false }));
  mockOpen = async (d) => d.adapter === "document_editor_upload"
    ? { restored: true, value: { form: { kind: "coggins_eia", title: "", issued_at: "", expires_at: "", issuer: "", supersedes_document_id: "", correction_reason: "" }, baseVersion: "new" } }
    : { restored: false };
  render(<HorseDocumentsSection horseId="h1" />);
  await screen.findByTestId("horse-documents-form");
  await settle();
  expect(mockSessions.find((s) => s.adapter === "document_editor_upload").conflicted).toBeFalsy();
  expect(screen.getByTestId("horse-documents-upload")).not.toBeDisabled();
});

test.each([["refused", () => Promise.reject(refusal)], ["slow, then refused", () => new Promise((_, no) => setTimeout(() => no(refusal), 25))]])("an accept %s reads the list again, says why, and holds nothing", async (_, reply) => {
  const { toast } = require("sonner");
  api.get.mockResolvedValueOnce(reviewer([row(), row({ id: "d2" })]));
  api.post.mockImplementation(reply);
  render(<HorseDocumentsSection horseId="h1" />);
  const accept = await screen.findByTestId("horse-documents-accept-d1");
  api.get.mockResolvedValue(reviewer([row({ review: { state: "accepted", reviewed_by_name: "Ada", reviewed_at: "2026-11-02" } }), row({ id: "d2" })]));
  fireEvent.click(accept);
  await screen.findByText(/Reviewed by Ada/);
  expect(toast.error).toHaveBeenCalledWith("This document was already accepted.");
  expect(screen.queryByTestId("horse-documents-accept-d1")).not.toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-accept-d2")).not.toBeDisabled();   // the next one is free
  await settle();
  expect(reviews()).toHaveLength(0);                                            // one tap keeps no draft
});

test.each([["changed", "error", "This document changed. Check it again."], ["already_accepted", null, "Another reviewer already accepted this document."]])("an accept that wrote nothing (%s) says so and reads the list again", async (review, kind, message) => {
  const { toast } = require("sonner");
  api.get.mockResolvedValue(reviewer([row()]));
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "d1", review } } });
  render(<HorseDocumentsSection horseId="h1" />);
  const accept = await screen.findByTestId("horse-documents-accept-d1");
  const reads = api.get.mock.calls.length;
  fireEvent.click(accept);
  await waitFor(() => expect(kind ? toast.error : toast).toHaveBeenCalledWith(message));
  expect(toast.success).not.toHaveBeenCalled();
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(reads));
  await waitFor(() => expect(accept).not.toBeDisabled());
});

test("a second tap while accepting sends one request", async () => {
  let finish;
  api.get.mockResolvedValue(reviewer([row()]));
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  render(<HorseDocumentsSection horseId="h1" />);
  const accept = await screen.findByTestId("horse-documents-accept-d1");
  fireEvent.click(accept);
  fireEvent.click(accept);
  await waitFor(() => expect(accept).toBeDisabled());
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: { result: { id: "d1", review: "accepted" } } }); });
});

test("Expiry unknown is its own labelled checkbox", async () => {
  api.get.mockResolvedValue(base({ review_required: true, can_review: false }));
  render(<HorseDocumentsSection horseId="h1" />);
  const box = await screen.findByRole("checkbox", { name: /expiry unknown/i });
  await userEvent.click(screen.getByText("Expiry unknown"));   // the words toggle it, not the date beside them
  expect(box).toBeChecked();
});
