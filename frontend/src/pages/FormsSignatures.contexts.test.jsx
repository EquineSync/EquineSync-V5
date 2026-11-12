import React from "react";
import { act, render, screen } from "@testing-library/react";

// FF-30-R004: a request's purpose and due date (COMMS_FEATURES=owner_document_contexts).
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => `date(${value})` }));
jest.mock("../components/AgreementTextCard", () => () => null);
const sheets = {};
jest.mock("../components/QuickAddSheet", () => props => { sheets[props.title] = props; return null; });
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

function wire(requestsData) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/requests") return Promise.resolve({ data: requestsData });
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [{ id: "t1", display_name: "T", document_type: "x", status: "active" }] } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/docusign-send/mode") return Promise.reject({ response: { status: 404 } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const requestFields = () => sheets["Create document request"].fields.map(field => field.key);
const row = (extra = {}) => ({ id: "r1", display_name: "Agreement r1", status: "draft", minor_status: "adult", ...extra });

beforeEach(() => { jest.clearAllMocks(); Object.keys(sheets).forEach(key => delete sheets[key]); });

test("switched off, the request form has no purpose or due date", async () => {
  wire({ requests: [row()] });
  await show();
  expect(requestFields()).not.toContain("purpose");
  expect(requestFields()).not.toContain("due_at");
  expect(requestFields()).toContain("expires_at");
});

test("switched on, the form asks for a purpose and a due date that isn't the expiry", async () => {
  wire({ requests: [row()], owner_contexts_enabled: true });
  await show();
  const fields = sheets["Create document request"].fields;
  const keys = fields.map(field => field.key);
  expect(keys.indexOf("purpose")).toBeGreaterThan(keys.indexOf("expires_at"));
  expect(fields.find(field => field.key === "purpose").label).toBe("Purpose (shown to the signer)");
  const due = fields.find(field => field.key === "due_at");
  expect(due.label).toBe("Due by (not the expiry)");
  expect(due.type).toBe("date");
});

const drafted = { template_id: "t1", purpose: "Winter board", due_at: "2026-11-20", guardian_user_ids: "" };

test("switched on, the purpose and due date are sent", async () => {
  wire({ requests: [], owner_contexts_enabled: true });
  await show();
  expect(sheets["Create document request"].transform(drafted)).toEqual(
    { template_id: "t1", purpose: "Winter board", due_at: "2026-11-20", guardian_user_ids: [] });
});

test("switched off, a purpose or due date restored from a draft is not sent", async () => {
  wire({ requests: [] });
  await show();
  expect(sheets["Create document request"].transform(drafted)).toEqual({ template_id: "t1", guardian_user_ids: [] });
});

test("a request's row shows its purpose and due date", async () => {
  wire({ requests: [row({ purpose: "Winter board", due_at: "2026-11-20" }), row({ id: "r2", display_name: "Agreement r2" })],
    owner_contexts_enabled: true });
  await show();
  expect(screen.getByText("Purpose: Winter board")).toBeInTheDocument();
  expect(screen.getByText("Due date(2026-11-20)")).toBeInTheDocument();
  expect(screen.getAllByText(/^Purpose:/)).toHaveLength(1);
});
