import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
import { toast } from "sonner";
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const notFound = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
const request = (id, extra = {}) => ({
  id, display_name: `Agreement ${id}`, status: "draft", workflow_kind: "provider_signature",
  document_type: "boarding_facility_services_agreement", signer_roles: ["subject"], ...extra,
});

function wire({ mode, requests }) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/docusign-send/mode") {
      return mode ? Promise.resolve({ data: { mode, document_types: ["boarding_facility_services_agreement", "media_photo_release"] } }) : notFound();
    }
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [{ id: "t1", display_name: "T", document_type: "x", status: "active" }] } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const row = id => screen.getByText(`Agreement ${id}`).closest("div.rounded-xl");
const requestLoads = () => api.get.mock.calls.filter(([url]) => url === "/document-signatures/requests").length;

beforeEach(() => jest.clearAllMocks());

test("with sending switched off nothing about sending appears", async () => {
  wire({ mode: null, requests: [request("r1")] });
  await show();
  expect(screen.queryByRole("button", { name: /send for signature/i })).toBeNull();
  expect(screen.queryByTestId("docusign-send-unavailable")).toBeNull();
  expect(screen.getByText(/Creates local requests and signer-role requirements only/)).toBeInTheDocument();
  expect(screen.getByText(/no envelope is sent/)).toBeInTheDocument();
});

test("switched on but not set up: a note, and no button", async () => {
  wire({ mode: "misconfigured", requests: [request("r1")] });
  await show();
  expect(screen.getByTestId("docusign-send-unavailable")).toHaveTextContent("Sending for signature isn't set up here yet.");
  expect(screen.queryByRole("button", { name: /send for signature/i })).toBeNull();
});

test("only an unsent DocuSign agreement of a sendable type offers the button", async () => {
  wire({ mode: "live", requests: [
    request("draft"),
    request("sent", { status: "sent" }),
    request("ack", { workflow_kind: "in_house_acknowledgement" }),
    request("other", { document_type: "arena_facility_rules_acknowledgement" }),
  ] });
  await show();
  expect(within(row("draft")).getByRole("button", { name: /send for signature/i })).toBeInTheDocument();
  expect(screen.queryByText(/no envelope is sent/)).toBeNull();
  for (const id of ["sent", "ack", "other"]) {
    expect(within(row(id)).queryByRole("button", { name: /send for signature/i })).toBeNull();
  }
});

test("sending asks first, posts to the request's send route, and reloads the list", async () => {
  wire({ mode: "live", requests: [request("r1", { signer_roles: ["subject", "facility_countersigner"] })] });
  api.post.mockResolvedValue({ data: {} });
  await show();
  fireEvent.click(screen.getByRole("button", { name: /send for signature/i }));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByText(/DocuSign emails the signer a copy/)).toHaveTextContent("You countersign for the barn.");
  expect(screen.queryByText(/Test mode/)).toBeNull();
  const before = requestLoads();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send now" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/r1/docusign-send", {});
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
  expect(requestLoads()).toBe(before + 1);
});

test("test mode says every copy goes to the test inbox; a minor's agreement names the guardians", async () => {
  wire({ mode: "sandbox", requests: [request("r1", { signer_roles: ["guardian"] })] });
  api.post.mockResolvedValue({ data: {} });
  await show();
  fireEvent.click(screen.getByRole("button", { name: /send for signature/i }));
  expect(screen.getByText(/each verified guardian/)).toBeInTheDocument();
  expect(screen.getByText(/Test mode: every copy goes to the test inbox/)).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send now" })); });
  expect(toast.success).toHaveBeenCalledWith("Sent in test mode, to the test inbox");
});

test("a refusal shows the server's words and keeps the choice open", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  api.post.mockRejectedValue({ response: { status: 422, data: { detail: {
    code: "agreement_text_required", message: "Store this agreement's text before sending it for signature." } } } });
  await show();
  fireEvent.click(screen.getByRole("button", { name: /send for signature/i }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send now" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Store this agreement's text before sending it for signature.");
  expect(screen.getByRole("button", { name: "Send now" })).toBeEnabled();
  expect(toast.success).not.toHaveBeenCalled();
});

test("a failure with no answer doesn't say it wasn't sent", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  api.post.mockRejectedValue(new Error("Network Error"));
  await show();
  fireEvent.click(screen.getByRole("button", { name: /send for signature/i }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send now" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Refresh to see whether it went before trying again.");
});

test("a second press while sending sends nothing more", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  let finish;
  api.post.mockReturnValue(new Promise(resolve => { finish = resolve; }));
  await show();
  fireEvent.click(screen.getByRole("button", { name: /send for signature/i }));
  fireEvent.click(screen.getByRole("button", { name: "Send now" }));
  expect(screen.getByRole("button", { name: "Sending…" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Sending…" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: {} }); });
});
