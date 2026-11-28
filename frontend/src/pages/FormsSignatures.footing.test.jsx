import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
  fmtDate: value => String(value || ""),
  fmtDateTime: value => String(value || ""),
}));
jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn(() => Promise.resolve(true)) }));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

// #1747: under a kept signed copy on the manager's request list, "Trainers who can open the signed copy".
const TITLE = "Trainers who can open the signed copy";
const request = (id, extra = {}) => ({
  id, display_name: `Agreement ${id}`, status: "completed", workflow_kind: "provider_signature",
  minor_status: "minor_13_to_17", document_type: "boarding_facility_services_agreement", signer_roles: ["guardian"], ...extra,
});
const GROUNDS = { applies: true, limit: 5, trainers: [] };

function wire(requests) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/docusign-send/mode") return Promise.reject({ response: { status: 404 } });
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: [] } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    if (url.endsWith("/trainer-grounds")) return Promise.resolve({ data: GROUNDS });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const row = id => screen.getByText(`Agreement ${id}`).closest("div.rounded-xl");
const asked = () => api.get.mock.calls.map(call => call[0]).filter(url => url.endsWith("/trainer-grounds"));

beforeEach(() => jest.clearAllMocks());

test("a request with a kept signed copy offers the panel, and one without does not", async () => {
  wire([request("kept", { signed_copy_status: "kept", signed_copy_can_open: true }),
    request("checking", { signed_copy_status: "checking", signed_copy_can_open: false }),
    request("plain", { status: "sent" })]);
  await show();
  expect(within(row("kept")).getByRole("button", { name: TITLE })).toBeInTheDocument();
  expect(within(row("checking")).queryByRole("button", { name: TITLE })).toBeNull();
  expect(within(row("plain")).queryByRole("button", { name: TITLE })).toBeNull();
  expect(asked()).toEqual([]);                          // nothing is asked until someone opens it
});

test("with the signed-copies switch off the list says nothing about signed copies, and there is no panel", async () => {
  wire([request("r1"), request("r2", { status: "sent" })]);
  await show();
  expect(screen.queryByRole("button", { name: TITLE })).toBeNull();
});

test("opening the panel asks for that request's trainers, and only that request's", async () => {
  wire([request("r1", { signed_copy_status: "kept", signed_copy_can_open: true }),
    request("r2", { signed_copy_status: "kept", signed_copy_can_open: true })]);
  await show();
  await act(async () => { fireEvent.click(within(row("r2")).getByRole("button", { name: TITLE })); });
  expect(asked()).toEqual(["/document-signatures/requests/r2/trainer-grounds"]);
  expect(within(row("r2")).getByText("No trainer can open this signed copy now.")).toBeInTheDocument();
  expect(within(row("r1")).queryByText("No trainer can open this signed copy now.")).toBeNull();
});
