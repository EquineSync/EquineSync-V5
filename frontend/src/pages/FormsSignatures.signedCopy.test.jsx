import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn(() => Promise.resolve(true)) }));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
import { api } from "../lib/api";
import { openProtectedFile } from "../lib/openProtectedFile";
import FormsSignatures from "./FormsSignatures";

// FF-30-R006 F1c: the manager's request list says where each signed copy stands and offers its downloads.
const request = (id, extra = {}) => ({
  id, display_name: `Agreement ${id}`, status: "completed", workflow_kind: "provider_signature", minor_status: "adult",
  document_type: "boarding_facility_services_agreement", signer_roles: ["subject"], ...extra,
});

function wire(requests) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/docusign-send/mode") return Promise.reject({ response: { status: 404 } });
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [] } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const row = id => screen.getByText(`Agreement ${id}`).closest("div.rounded-xl");

beforeEach(() => jest.clearAllMocks());

test("each request says where its signed copy stands, and one the list says nothing about says nothing", async () => {
  wire([request("kept", { signed_copy_status: "kept", signed_copy_can_open: true, signed_copy_test: false }),
    request("failed", { signed_copy_status: "not_checked", signed_copy_can_open: false, signed_copy_test: true }),
    request("plain", { status: "sent" })]);
  await show();
  expect(within(row("kept")).getByText("Signed copy kept")).toBeInTheDocument();
  expect(within(row("kept")).queryByText(/Test signature/)).toBeNull();
  expect(within(row("failed")).getByText("Signed copy could not be checked. Ask EquineSync support.")).toBeInTheDocument();
  expect(within(row("failed")).getByText("Test signature (DocuSign sandbox), not a legal signature")).toBeInTheDocument();
  expect(within(row("failed")).queryByRole("button", { name: /^Download the/ })).toBeNull();
  expect(within(row("plain")).queryByText(/signed copy/i)).toBeNull();
});

test("a download asks the staff route for that request's copy", async () => {
  wire([request("r1", { signed_copy_status: "kept", signed_copy_can_open: true, signed_copy_test: false })]);
  await show();
  await act(async () => { fireEvent.click(within(row("r1")).getByRole("button", { name: "Download the signed agreement (PDF)" })); });
  expect(openProtectedFile).toHaveBeenCalledWith("/document-signatures/requests/r1/signed-copy", "signed-agreement-r1.pdf",
    { requestConfig: { params: { part: "document" } } });
});
