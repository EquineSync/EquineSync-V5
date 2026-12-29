import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: value => `date(${value})` }));
jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn(() => Promise.resolve(true)) }));
import { api } from "../lib/api";
import { openProtectedFile } from "../lib/openProtectedFile";
import OwnerDocuments from "./OwnerDocuments";

// FF-30-R006 F1c: My Documents says where each signed copy stands and offers the downloads the server allows.
const doc = (id, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`,
  document_type: "boarding_facility_services_agreement", status: "completed", required_signer_count: 1, ...extra });

function wire(documents) {
  api.get.mockImplementation(url => (url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents, live_signing_enabled: false } })
    : Promise.reject(new Error(`unexpected ${url}`))));
}
const show = async () => { await act(async () => { render(<OwnerDocuments />); }); };
const card = id => screen.getByTestId(`owner-document-card-${id}`);

beforeEach(() => jest.clearAllMocks());

test("each card says where its signed copy stands, and a card the list says nothing about says nothing", async () => {
  wire([doc("kept", { signed_copy_status: "kept", signed_copy_can_open: true, signed_copy_test: true }),
    doc("checking", { signed_copy_status: "checking", signed_copy_can_open: false, signed_copy_test: false }),
    doc("failed", { signed_copy_status: "not_checked", signed_copy_can_open: false, signed_copy_test: false }),
    doc("plain")]);
  await show();
  expect(within(card("kept")).getByText("Signed copy kept")).toBeInTheDocument();
  expect(within(card("kept")).getByText("Test signature (DocuSign sandbox), not a legal signature")).toBeInTheDocument();
  expect(within(card("checking")).getByText("Checking the signed copy")).toBeInTheDocument();
  expect(within(card("failed")).getByText("Signed copy could not be checked. Ask EquineSync support.")).toBeInTheDocument();
  expect(within(card("plain")).queryByText(/signed copy/i)).toBeNull();
  expect(screen.getAllByRole("button", { name: /^Download the/ })).toHaveLength(2);
  expect(within(card("checking")).queryByRole("button", { name: /^Download the/ })).toBeNull();
});

test("a download asks My Documents' route for that card's copy", async () => {
  wire([doc("r1", { signed_copy_status: "kept", signed_copy_can_open: true, signed_copy_test: false })]);
  await show();
  await act(async () => { fireEvent.click(within(card("r1")).getByRole("button", { name: "Download the Signing Certificate (PDF)" })); });
  expect(openProtectedFile).toHaveBeenCalledWith("/owner-portal/documents/r1/signed-copy", "signing-certificate-r1.pdf",
    { requestConfig: { params: { part: "certificate" } } });
});

// FF-30-R006: a change this person signed that isn't in effect, or was ended, says so on its own card.
test("a signed change that isn't in effect says so on its card, and any other card says nothing of it", async () => {
  const lines = {
    checking: "This change isn't in effect yet. Its signed copy is still being checked.",
    not_checked: "This change isn't in effect, because its signed copy could not be checked. The earlier signed agreement stands.",
    lapsed: "Lapsed: this change's signed copy could not be checked, so it never took effect. The earlier signed agreement stands.",
  };
  wire([doc("checking", { signed_change: "checking", signed_copy_status: "checking" }),
    doc("not_checked", { signed_change: "not_checked", signed_copy_status: "not_checked" }),
    doc("lapsed", { status: "voided", signed_change: "lapsed", signed_copy_status: "not_checked" }),
    doc("plain", { signed_copy_status: "kept" }), doc("unknown", { signed_change: "something_new" })]);
  await show();
  Object.entries(lines).forEach(([id, said]) => {
    Object.entries(lines).forEach(([other, line]) => {
      const shown = within(card(id)).queryByText(line);
      if (other === id) expect(shown).toBeInTheDocument(); else expect(shown).toBeNull();
    });
    expect(within(card(id)).getByText(said)).toBeInTheDocument();
  });
  ["plain", "unknown"].forEach(id => expect(within(card(id)).queryByText(/this change/i)).toBeNull());
  expect(within(card("lapsed")).getByText("voided")).toBeInTheDocument();
});
