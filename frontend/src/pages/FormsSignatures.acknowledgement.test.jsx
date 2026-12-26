// FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts): barn management offers an adult's in-house acknowledgement
// in the app, and the request then says in words where it stands, never that it was signed.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
import { toast } from "sonner";
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const request = extra => ({ id: "r1", display_name: "Arena rules", status: "draft", workflow_kind: "in_house_acknowledgement",
  minor_status: "adult", subject_user_id: "owner", document_type: "arena_facility_rules_acknowledgement", ...extra });
let listed;
function wire(requests, on = true) {
  listed = requests;
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [{ id: "t1", display_name: "T", document_type: "x", status: "active" }] } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests: listed, acknowledgement_receipts_enabled: on } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    if (url === "/document-signatures/docusign-send/mode") return Promise.reject({ response: { status: 404 } });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const row = () => screen.getByText("Arena rules").closest("div.rounded-xl");
const offerButton = () => screen.queryByRole("button", { name: "Offer in the App: Arena rules" });

beforeEach(() => jest.clearAllMocks());

test("an adult's in-house acknowledgement can be offered in the app, and then says so", async () => {
  wire([request()]);
  await show();
  api.post.mockResolvedValue({ data: { request_id: "r1", acknowledgement: { state: "offered", version: 2 } } });
  const before = api.get.mock.calls.filter(([url]) => url === "/document-signatures/requests").length;
  listed = [request({ status: "sent", acknowledgement: { state: "offered", version: 2 } })];
  await act(async () => { fireEvent.click(offerButton()); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/r1/acknowledgement-offer");
  expect(toast.success).toHaveBeenCalledWith("Offered in the app");
  expect(api.get.mock.calls.filter(([url]) => url === "/document-signatures/requests").length).toBe(before + 1);
  expect(within(row()).getByText("Offered in the app (version 2). Waiting for them to accept or refuse it.")).toHaveAttribute("role", "status");
  expect(offerButton()).toBeNull();
});

test.each([
  ["accepted", "Accepted in the app (version 2). This isn't a legal signature."],
  ["refused", "Refused in the app (version 2)."],
])("a %s acknowledgement says so in words", async (state, words) => {
  wire([request({ acknowledgement: { state, version: 2 } })]);
  await show();
  expect(within(row()).getByText(words)).toHaveAttribute("role", "status");
  expect(offerButton()).toBeNull();
});

test("a refused offer shows the server's words", async () => {
  wire([request()]);
  await show();
  api.post.mockRejectedValue({ response: { status: 422, data: { detail: { code: "acknowledgement_text_required",
    message: "Store this acknowledgement's text before offering it." } } } });
  await act(async () => { fireEvent.click(offerButton()); });
  expect(within(row()).getByRole("alert")).toHaveTextContent("Store this acknowledgement's text before offering it.");
  expect(offerButton()).toBeEnabled();
});

test("a minor's acknowledgement isn't offered, and says why", async () => {
  wire([request({ minor_status: "minor_13_to_17" })]);
  await show();
  expect(offerButton()).toBeNull();
  expect(within(row()).getByText("A minor's acknowledgement is given by a guardian, which can't be offered in the app yet.")).toBeInTheDocument();
});

test("switched off, or for a DocuSign agreement, nothing is offered", async () => {
  wire([request()], false);
  await show();
  expect(offerButton()).toBeNull();
  wire([request({ workflow_kind: "provider_signature" })]);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(offerButton()).toBeNull();
  expect(within(row()).queryByText(/in the app/i)).toBeNull();
});

test("an adult without an account isn't offered, and says why", async () => {
  wire([request({ subject_user_id: null })]);
  await show();
  expect(offerButton()).toBeNull();
  expect(within(row()).getByText("The person this is about needs an EquineSync account to answer it in the app.")).toBeInTheDocument();
});

// Review 10: the button goes once it is offered, so focus moves to the line saying where it now stands.
test("after offering, focus moves from the button that went to the line saying it was offered", async () => {
  wire([request()]);
  await show();
  api.post.mockResolvedValue({ data: { request_id: "r1", acknowledgement: { state: "offered", version: 2 } } });
  listed = [request({ status: "sent", acknowledgement: { state: "offered", version: 2 } })];
  const button = offerButton();
  button.focus();
  await act(async () => { fireEvent.click(button); });
  expect(within(row()).getByText("Offered in the app (version 2). Waiting for them to accept or refuse it.")).toHaveFocus();
});
