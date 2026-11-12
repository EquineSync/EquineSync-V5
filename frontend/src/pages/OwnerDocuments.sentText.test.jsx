import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const TEXT = "Boarding agreement\n1. Board is due on the 1st.\n2. Turnout as posted.\n";
const COPY = { request_id: "r1", title: "Boarding agreement", version: 3, sha256: "ab".repeat(32), sent_at: "2026-11-10T12:00:00Z", text: TEXT };
const doc = (id, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`, document_type: "boarding_facility_services_agreement",
  status: "sent", required_signer_count: 1, ...extra });

function wire(documents, sentText = () => Promise.resolve({ data: COPY })) {
  api.get.mockImplementation(url => {
    if (url === "/owner-portal/documents") return Promise.resolve({ data: { documents, live_signing_enabled: false } });
    if (url.endsWith("/sent-text")) return sentText(url);
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}
const show = async () => { await act(async () => { render(<OwnerDocuments />); }); };
const card = id => screen.getByTestId(`owner-document-card-${id}`);
const openButton = () => screen.getByRole("button", { name: "Read the agreement you were sent" });
const sentTextCalls = () => api.get.mock.calls.filter(([url]) => url.endsWith("/sent-text")).length;

beforeEach(() => jest.clearAllMocks());

test("nothing to read unless the list says this person's sent text can be read", async () => {
  wire([doc("plain"), doc("no", { sent_text_available: false }), { id: "f1", kind: "local_acknowledgement", display_name: "Rules", status: "sent" }]);
  await show();
  expect(screen.queryByRole("button", { name: /read the agreement/i })).toBeNull();
  expect(screen.getByText(/Sending a document for signature isn't available here yet\./)).toBeInTheDocument();
});

test("opening it loads that request's own sent text, shows it exactly, and moves focus to it", async () => {
  wire([doc("r1", { sent_text_available: true }), doc("r2")]);
  await show();
  expect(within(card("r2")).queryByRole("button", { name: /read the agreement/i })).toBeNull();
  await act(async () => { fireEvent.click(within(card("r1")).getByRole("button", { name: "Read the agreement you were sent" })); });
  expect(api.get).toHaveBeenCalledWith("/owner-portal/documents/r1/sent-text");
  const heading = screen.getByRole("heading", { name: "Version 3, as sent to you on date(2026-11-10T12:00:00Z)" });
  expect(heading).toHaveFocus();
  expect(screen.getByLabelText("Agreement text").textContent).toBe(TEXT);
  expect(screen.getByText(COPY.sha256)).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "The agreement you were sent: Agreement r1" })).toBeInTheDocument();
});

test("the download is the sent text byte for byte, named for the agreement and its version", async () => {
  wire([doc("r1", { sent_text_available: true })]);
  const blobs = [];
  const names = [];
  const created = jest.fn(blob => { blobs.push(blob); return "blob:fake"; });
  const revoked = jest.fn();
  const original = { create: URL.createObjectURL, revoke: URL.revokeObjectURL, click: HTMLAnchorElement.prototype.click };
  URL.createObjectURL = created;
  URL.revokeObjectURL = revoked;
  HTMLAnchorElement.prototype.click = function click() { names.push(this.download); };
  try {
    await show();
    await act(async () => { fireEvent.click(openButton()); });
    fireEvent.click(screen.getByRole("button", { name: "Download a copy (.txt)" }));
    expect(names).toEqual(["Boarding agreement (version 3).txt"]);
    expect(blobs).toHaveLength(1);
    const body = await new Promise(resolve => { const reader = new FileReader(); reader.onload = () => resolve(reader.result); reader.readAsText(blobs[0]); });
    expect(body).toBe(TEXT);
    expect(blobs[0].type).toBe("text/plain;charset=utf-8");
    expect(revoked).toHaveBeenCalledWith("blob:fake");
  } finally {
    URL.createObjectURL = original.create;
    URL.revokeObjectURL = original.revoke;
    HTMLAnchorElement.prototype.click = original.click;
  }
});

test("a refusal shows the server's words and no text", async () => {
  wire([doc("r1", { sent_text_available: true })], () => Promise.reject({ response: { status: 409, data: { detail: {
    code: "agreement_text_integrity_failed", message: "The stored text of the copy you were sent fails its check, so it can't be shown." } } } }));
  await show();
  await act(async () => { fireEvent.click(openButton()); });
  expect(screen.getByRole("alert")).toHaveTextContent("The stored text of the copy you were sent fails its check, so it can't be shown.");
  expect(screen.queryByLabelText("Agreement text")).toBeNull();
  expect(screen.queryByRole("button", { name: /download/i })).toBeNull();
});

test("Hide returns focus to the button, and opening again doesn't load it twice", async () => {
  wire([doc("r1", { sent_text_available: true })]);
  await show();
  await act(async () => { fireEvent.click(openButton()); });
  fireEvent.click(screen.getByRole("button", { name: "Hide" }));
  expect(openButton()).toHaveFocus();
  await act(async () => { fireEvent.click(openButton()); });
  expect(sentTextCalls()).toBe(1);
  expect(screen.getByRole("heading", { name: /Version 3/ })).toHaveFocus();
});
