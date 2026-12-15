// FF-30-R009 PR B: a signed request on Forms & Signatures offers its amendments only when the request list says
// amendments are on (both switches, GET /document-signatures/requests agreement_amendments_enabled).
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "manager-1", barn_id: "barn-1", role: "barn_manager" } }),
}));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  fmtDate: value => String(value || ""),
  activeBarn: { get: () => null },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/AgreementTextCard", () => () => null);

const signedRequest = { id: "req-1", display_name: "Boarding agreement", template_id: "tpl-1", status: "completed",
  local_status: "completed", workflow_kind: "provider_signature", minor_status: "adult", required_signer_count: 1 };

function wire(amendmentsOn) {
  api.get.mockImplementation(async url => {
    if (url === "/document-signatures/requests") {
      return { data: { requests: [signedRequest], agreement_amendments_enabled: amendmentsOn } };
    }
    if (url === "/document-signatures/docusign-send/mode") throw { response: { status: 404 } };
    return { data: { document_types: {}, templates: [], requests: [], records: [] } };
  });
}

beforeEach(() => jest.clearAllMocks());

test("a signed request offers its amendments when amendments are on", async () => {
  wire(true);
  await act(async () => { render(<FormsSignatures />); });
  expect(await screen.findByRole("button", { name: "Amendments: Boarding agreement" })).toBeInTheDocument();
});

test("nothing about amendments shows while they're off", async () => {
  wire(false);
  await act(async () => { render(<FormsSignatures />); });
  await screen.findByText("Boarding agreement");
  expect(screen.queryByRole("button", { name: "Amendments: Boarding agreement" })).not.toBeInTheDocument();
});

test("an open amendments panel is read again when the list is refreshed", async () => {
  wire(true);
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/document-signatures/requests/req-1/amendments").length;
  const base = api.get.getMockImplementation();
  api.get.mockImplementation(async url => url === "/document-signatures/requests/req-1/amendments"
    ? { data: { request_id: "req-1", agreement_id: null, versions: [], pending: null, signed_text_version: 1 } }
    : base(url));
  await act(async () => { render(<FormsSignatures />); });
  await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Amendments: Boarding agreement" })); });
  expect(reads()).toBe(1);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(reads()).toBe(2);
});
