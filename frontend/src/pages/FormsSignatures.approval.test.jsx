// FF-30-R001 PR A (COMMS_FEATURES=approved_template_issuance): an agreement is issued only from an approved template, and
// nothing approves one yet. The template list says so in words beside each template, and a refused send shows why.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
import { toast } from "sonner";
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const NOT_APPROVED = "Not approved for issuing: template approval isn't set up yet.";
const SEND_REFUSED = "This agreement's template isn't approved for issuing yet, so it wasn't sent. Issuing waits on template "
  + "approval, which isn't set up: who approves an agreement template is still being decided.";
const template = extra => ({ id: "t1", display_name: "Boarding agreement", document_type: "boarding_facility_services_agreement",
  workflow_kind: "provider_signature", status: "active", ...extra });
const request = { id: "r1", display_name: "Agreement r1", status: "draft", workflow_kind: "provider_signature", minor_status: "adult",
  document_type: "boarding_facility_services_agreement", signer_roles: ["subject"] };

function wire(templates) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/docusign-send/mode") {
      return Promise.resolve({ data: { mode: "sandbox", document_types: ["boarding_facility_services_agreement"] } });
    }
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests: [request] } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const card = () => screen.getByText("Boarding agreement").closest("div.rounded-xl");

beforeEach(() => jest.clearAllMocks());

test("each template says in words that it isn't approved for issuing", async () => {
  wire([template({ approval: { state: "approval_profile_needed", message: NOT_APPROVED } })]);
  await show();
  expect(within(card()).getByText(NOT_APPROVED)).toBeVisible();
});

test("switched off (no approval in the list) nothing about approval is said", async () => {
  wire([template()]);
  await show();
  expect(screen.queryByText(NOT_APPROVED)).toBeNull();
  expect(within(card()).queryByText(/approv/i)).toBeNull();
});

test("a send refused for want of an approval shows the server's words and sends nothing", async () => {
  wire([template({ approval: { state: "approval_profile_needed", message: NOT_APPROVED } })]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: {
    code: "approval_profile_needed", dependency: "template_approval_policy", message: SEND_REFUSED } } } });
  await show();
  fireEvent.click(screen.getByRole("button", { name: "Send for Signature: Agreement r1" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send Now" })); });
  expect(screen.getByRole("alert")).toHaveTextContent(SEND_REFUSED);
  expect(toast.success).not.toHaveBeenCalled();
});
