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
  id, display_name: `Agreement ${id}`, status: "draft", workflow_kind: "provider_signature", minor_status: "adult",
  document_type: "boarding_facility_services_agreement", signer_roles: ["subject"], ...extra,
});

let listed = [];
function wire({ mode, requests }) {
  listed = requests;
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/docusign-send/mode") {
      return mode ? Promise.resolve({ data: { mode, document_types: ["boarding_facility_services_agreement", "trainer_service_provider_agreement"] } }) : notFound();
    }
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [{ id: "t1", display_name: "T", document_type: "x", status: "active" }] } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests: listed } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const row = id => screen.getByText(`Agreement ${id}`).closest("div.rounded-xl");
const openButton = id => screen.getByRole("button", { name: `Send for signature: Agreement ${id}` });
const requestLoads = () => api.get.mock.calls.filter(([url]) => url === "/document-signatures/requests").length;
const sendNow = async () => { await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send now" })); }); };

beforeEach(() => jest.clearAllMocks());

test("with sending switched off nothing about sending appears", async () => {
  wire({ mode: null, requests: [request("r1")] });
  await show();
  expect(screen.queryByRole("button", { name: /for signature/i })).toBeNull();
  expect(screen.queryByTestId("docusign-send-unavailable")).toBeNull();
  expect(screen.getByText(/Creates local requests and signer-role requirements only/)).toBeInTheDocument();
  expect(screen.getByText(/no envelope is sent/)).toBeInTheDocument();
  expect(screen.getByText(/without claiming live legal delivery/)).toBeInTheDocument();
});

test("switched on but not set up: a note, and no button", async () => {
  wire({ mode: "misconfigured", requests: [request("r1")] });
  await show();
  expect(screen.getByTestId("docusign-send-unavailable")).toHaveTextContent("Sending for signature isn't set up here yet.");
  expect(screen.queryByRole("button", { name: /for signature/i })).toBeNull();
  expect(screen.getByText(/without claiming live legal delivery/)).toBeInTheDocument();
});

test("only an unsent DocuSign agreement of a sendable type offers the button, named for its agreement", async () => {
  wire({ mode: "live", requests: [
    request("draft"),
    request("sent", { status: "sent" }),
    request("ack", { workflow_kind: "in_house_acknowledgement" }),
    request("other", { document_type: "arena_facility_rules_acknowledgement" }),
  ] });
  await show();
  expect(within(row("draft")).getByRole("button", { name: "Send for signature: Agreement draft" })).toBeInTheDocument();
  expect(screen.queryByText(/no envelope is sent/)).toBeNull();
  expect(screen.queryByText(/without claiming live legal delivery/)).toBeNull();
  expect(screen.getByText(/EquineSync never creates one/)).toBeInTheDocument();
  for (const id of ["sent", "ack", "other"]) {
    expect(within(row(id)).queryByRole("button", { name: /for signature/i })).toBeNull();
  }
});

test("an adult's agreement: asks first, says the barn countersigns after, posts, reloads and keeps focus on the row", async () => {
  wire({ mode: "live", requests: [request("r1", { signer_roles: ["subject", "facility_countersigner"] })] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent", mode: "live" } } });
  await show();
  fireEvent.click(openButton("r1"));
  expect(api.post).not.toHaveBeenCalled();
  const panel = screen.getByRole("group", { name: "Send for signature: Agreement r1" });
  expect(panel).toHaveFocus();
  expect(panel).toHaveTextContent("DocuSign emails the signer a copy of the stored agreement text to sign. Once they've signed, DocuSign emails you to countersign for the barn.");
  expect(panel).not.toHaveTextContent(/guardian/i);
  expect(screen.queryByText(/Test mode/)).toBeNull();
  const before = requestLoads();
  await sendNow();
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/r1/docusign-send", {});
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
  expect(requestLoads()).toBe(before + 1);
  expect(row("r1")).toHaveFocus();
});

test("a minor's agreement the barn countersigns: guardians each get a copy, after the barn signs theirs", async () => {
  wire({ mode: "sandbox", requests: [request("r1", { minor_status: "minor_13_to_17", signer_roles: ["guardian", "facility_countersigner"] })] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent_to_guardians", mode: "sandbox", guardian_copies_sent: 2, guardian_copies_not_sent: 0 } } });
  await show();
  fireEvent.click(openButton("r1"));
  const panel = screen.getByRole("group", { name: "Send for signature: Agreement r1" });
  expect(panel).toHaveTextContent("DocuSign sends each verified guardian their own copy and the minor doesn't sign. The first guardian to sign completes it");
  expect(panel).toHaveTextContent("You countersign each guardian's copy first: DocuSign emails you one copy per guardian, and each guardian is emailed once you've signed theirs.");
  expect(panel).toHaveTextContent("Test mode: DocuSign's emails go to the test inbox, not to the people named. The guardians are still told in EquineSync that it was sent.");
  await sendNow();
  expect(toast.success).toHaveBeenCalledWith("Sent in test mode to 2 guardians");
  expect(screen.queryByRole("status")).toBeNull();
});

test("the route, not the signer roles, decides a minor's agreement goes to the guardians", async () => {
  wire({ mode: "live", requests: [request("r1", { document_type: "trainer_service_provider_agreement", minor_status: "unknown", signer_roles: ["subject", "facility_countersigner"] })] });
  await show();
  fireEvent.click(openButton("r1"));
  const panel = screen.getByRole("group", { name: "Send for signature: Agreement r1" });
  expect(panel).toHaveTextContent("each verified guardian their own copy");
  expect(panel).not.toHaveTextContent("DocuSign emails the signer");
});

test("guardian copies that couldn't be sent are said beside the request, and the rest can be sent", async () => {
  wire({ mode: "live", requests: [request("r1", { minor_status: "under_13", signer_roles: ["guardian"] })] });
  api.post.mockImplementation(async () => {
    listed = [request("r1", { minor_status: "under_13", signer_roles: ["guardian"], status: "sent", guardian_copies: { sent: 1, not_sent: 2 } })];
    return { data: { docusign_send: { state: "sent_to_guardians", mode: "live", guardian_copies_sent: 1, guardian_copies_not_sent: 2 } } };
  });
  await show();
  fireEvent.click(openButton("r1"));
  await sendNow();
  expect(toast.success).toHaveBeenCalledWith("Sent to 1 guardian; 2 guardians' copies couldn't be sent");
  expect(within(row("r1")).getByRole("status")).toHaveTextContent("Sent to 1 guardian. 2 guardians' copies couldn't be sent.");
  expect(within(row("r1")).getByRole("button", { name: "Send the remaining copies: Agreement r1" })).toBeInTheDocument();
});

test("sending the remaining copies says only the missing ones go, and posts to the same route", async () => {
  wire({ mode: "live", requests: [request("r1", { minor_status: "minor_13_to_17", signer_roles: ["guardian", "facility_countersigner"],
    status: "sent", guardian_copies: { sent: 2, not_sent: 1 } })] });
  api.post.mockImplementation(async () => {
    listed = [request("r1", { minor_status: "minor_13_to_17", signer_roles: ["guardian", "facility_countersigner"],
      status: "sent", guardian_copies: { sent: 3, not_sent: 0 } })];
    return { data: { docusign_send: { state: "sent_to_guardians", mode: "live", guardian_copies_sent: 3, guardian_copies_not_sent: 0 } } };
  });
  await show();
  expect(within(row("r1")).getByRole("status")).toHaveTextContent("Sent to 2 guardians. 1 guardian's copy couldn't be sent.");
  fireEvent.click(screen.getByRole("button", { name: "Send the remaining copies: Agreement r1" }));
  const panel = screen.getByRole("group", { name: "Send the remaining copies: Agreement r1" });
  expect(panel).toHaveTextContent("1 guardian's copy couldn't be sent last time. Sending again sends only the missing copies: a guardian who already has one isn't sent another, and each guardian is checked again first. You countersign each new copy first.");
  await sendNow();
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/r1/docusign-send", {});
  expect(toast.success).toHaveBeenCalledWith("Sent to 3 guardians");
  expect(within(row("r1")).queryByRole("status")).toBeNull();
  expect(within(row("r1")).queryByRole("button", { name: /send/i })).toBeNull();
});

test("a copy still missing after a retry can be sent again, but only once the list has reloaded", async () => {
  const stillMissing = () => request("r1", { minor_status: "under_13", signer_roles: ["guardian"], status: "sent", guardian_copies: { sent: 1, not_sent: 1 } });
  wire({ mode: "live", requests: [stillMissing()] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent_to_guardians", mode: "live", guardian_copies_sent: 1, guardian_copies_not_sent: 1 } } });
  await show();
  let reloaded;
  const getOld = api.get.getMockImplementation();
  api.get.mockImplementation(url => (url === "/document-signatures/requests"
    ? new Promise(resolve => { reloaded = () => resolve({ data: { requests: [stillMissing()] } }); })
    : getOld(url)));
  fireEvent.click(screen.getByRole("button", { name: "Send the remaining copies: Agreement r1" }));
  await sendNow();
  expect(toast.success).toHaveBeenCalledWith("Sent to 1 guardian; 1 guardian's copy couldn't be sent");
  expect(within(row("r1")).queryByRole("button", { name: /send/i })).toBeNull();
  await act(async () => { reloaded(); });
  expect(within(row("r1")).getByRole("button", { name: "Send the remaining copies: Agreement r1" })).toBeInTheDocument();
});

test("nothing is offered or said once every copy went, or the request is no longer sent", async () => {
  wire({ mode: "live", requests: [
    request("all", { minor_status: "under_13", status: "sent", guardian_copies: { sent: 2, not_sent: 0 } }),
    request("done", { minor_status: "under_13", status: "completed", guardian_copies: { sent: 1, not_sent: 1 } }),
    request("adult", { status: "sent" }),
  ] });
  await show();
  for (const id of ["all", "done", "adult"]) {
    expect(within(row(id)).queryByRole("button", { name: /send/i })).toBeNull();
    expect(within(row(id)).queryByRole("status")).toBeNull();
  }
});

test("a refusal shows the server's words and keeps the choice open; Cancel clears it and returns focus", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  api.post.mockRejectedValue({ response: { status: 422, data: { detail: {
    code: "agreement_text_required", message: "Store this agreement's text before sending it for signature." } } } });
  await show();
  fireEvent.click(openButton("r1"));
  await sendNow();
  expect(screen.getByRole("alert")).toHaveTextContent("Store this agreement's text before sending it for signature.");
  expect(screen.getByRole("button", { name: "Send now" })).toBeEnabled();
  expect(toast.success).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(openButton("r1")).toHaveFocus();
});

test("a failure with no answer doesn't say it wasn't sent", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  api.post.mockRejectedValue(new Error("Network Error"));
  await show();
  fireEvent.click(openButton("r1"));
  await sendNow();
  expect(screen.getByRole("alert")).toHaveTextContent("Refresh to see whether it went before trying again.");
});

test("a second press while sending sends nothing more", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  let finish;
  api.post.mockReturnValue(new Promise(resolve => { finish = resolve; }));
  await show();
  fireEvent.click(openButton("r1"));
  fireEvent.click(screen.getByRole("button", { name: "Send now" }));
  expect(screen.getByRole("button", { name: "Sending…" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Sending…" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: {} }); });
});

test("once sent, the button doesn't come back while the list reloads, or if the reload fails", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent", mode: "live" } } });
  await show();
  api.get.mockImplementation(url => (url === "/document-signatures/requests" ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: {} })));
  fireEvent.click(openButton("r1"));
  await sendNow();
  expect(toast.success).toHaveBeenCalledWith("Sent for signature");
  expect(screen.getByText("Agreement r1")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /send for signature/i })).toBeNull();
});

test("a send doesn't pull focus back from somewhere the person has moved to", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  let reloaded;
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent", mode: "live" } } });
  await show();
  const refreshButton = screen.getByTestId("forms-refresh");
  api.get.mockImplementation(url => (url === "/document-signatures/requests"
    ? new Promise(resolve => { reloaded = () => resolve({ data: { requests: [request("r1", { status: "sent" })] } }); })
    : Promise.resolve({ data: {} })));
  fireEvent.click(openButton("r1"));
  await sendNow();
  refreshButton.focus();
  await act(async () => { reloaded(); });
  expect(refreshButton).toHaveFocus();
});

const changed = () => Promise.reject({ response: { status: 403, data: { detail: {
  code: "AUTHORIZATION_CHANGED_RETRY", message: "Authorization changed. Refresh and try again." } } } });

test("changed guardian details: the remaining copies can't go from this request, and a draft needs a new one", async () => {
  wire({ mode: "live", requests: [
    request("rest", { minor_status: "under_13", status: "sent", guardian_copies: { sent: 1, not_sent: 1 } }),
    request("new", { minor_status: "under_13" }),
  ] });
  api.post.mockImplementation(changed);
  await show();
  fireEvent.click(screen.getByRole("button", { name: "Send the remaining copies: Agreement rest" }));
  await sendNow();
  expect(within(row("rest")).getByRole("alert")).toHaveTextContent("The guardians' details have changed since this agreement was sent, so its missing copies can't be sent from this request. A new request goes to every verified guardian, so those who already received a copy get it again.");
  fireEvent.click(within(row("rest")).getByRole("button", { name: "Cancel" }));
  fireEvent.click(openButton("new"));
  await sendNow();
  expect(within(row("new")).getByRole("alert")).toHaveTextContent("The guardians' details have changed since this request was made, so it can't be sent. Create a new request.");
  expect(screen.queryByText(/Refresh and try again/)).toBeNull();
});

test("after a send whose reload failed, the next good load offers the copies still missing", async () => {
  const stillMissing = () => request("r1", { minor_status: "under_13", signer_roles: ["guardian"], status: "sent", guardian_copies: { sent: 1, not_sent: 1 } });
  wire({ mode: "live", requests: [stillMissing()] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent_to_guardians", mode: "live", guardian_copies_sent: 1, guardian_copies_not_sent: 1 } } });
  await show();
  const getOld = api.get.getMockImplementation();
  api.get.mockImplementation(url => (url === "/document-signatures/requests" ? Promise.reject(new Error("Network Error")) : getOld(url)));
  fireEvent.click(screen.getByRole("button", { name: "Send the remaining copies: Agreement r1" }));
  await sendNow();
  expect(within(row("r1")).queryByRole("button", { name: /send/i })).toBeNull();
  api.get.mockImplementation(getOld);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(within(row("r1")).getByRole("button", { name: "Send the remaining copies: Agreement r1" })).toBeInTheDocument();
});

test("a load that started before a send and finishes after it never brings the button back", async () => {
  wire({ mode: "live", requests: [request("r1")] });
  api.post.mockResolvedValue({ data: { docusign_send: { state: "sent", mode: "live" } } });
  await show();
  const getOld = api.get.getMockImplementation();
  let older;
  api.get.mockImplementation(url => (url === "/document-signatures/requests"
    ? new Promise(resolve => { older = () => resolve({ data: { requests: [request("r1")] } }); })   // the pre-send rows
    : getOld(url)));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  const finishOlder = older;
  api.get.mockImplementation(url => (url === "/document-signatures/requests"
    ? Promise.resolve({ data: { requests: [request("r1", { status: "sent" })] } })
    : getOld(url)));
  fireEvent.click(openButton("r1"));
  await sendNow();
  expect(within(row("r1")).getByText("sent")).toBeInTheDocument();
  await act(async () => { finishOlder(); });
  expect(within(row("r1")).getByText("sent")).toBeInTheDocument();
  expect(within(row("r1")).queryByRole("button", { name: /send/i })).toBeNull();
});
