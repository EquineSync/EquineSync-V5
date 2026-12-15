// FF-30-R009 PR B: My Documents offers a waiting change for the person's decision on its card, and reads the list
// again once they've decided.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const doc = (id, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`,
  document_type: "boarding_facility_services_agreement", status: "completed", required_signer_count: 1, ...extra });
const PROPOSAL = { number: 2, signing_live: false, effective_from: "2026-12-24", effects: "Board moves.",
  terms_hash: "h".repeat(64), before: { version: 1, text: "old" }, after: { version: 2, text: "new" },
  changed_lines: [{ removed: "old", added: "new" }] };
const card = id => screen.getByTestId(`owner-document-card-${id}`);

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async url => {
    if (url === "/owner-portal/documents") {
      return { data: { documents: [doc("waiting", { amendment_waiting: { number: 2 } }), doc("plain")], live_signing_enabled: false } };
    }
    if (url === "/owner-portal/documents/waiting/amendment") return { data: PROPOSAL };
    throw new Error(`unexpected ${url}`);
  });
});

test("only the card with a change waiting offers it, and deciding reads the list again", async () => {
  api.post.mockResolvedValue({ data: { accepted: true } });
  await act(async () => { render(<OwnerDocuments />); });
  expect(within(card("plain")).queryByRole("button", { name: /Review the proposed change/ })).not.toBeInTheDocument();
  await act(async () => {
    fireEvent.click(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" }));
  });
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/owner-portal/documents").length;
  const before = reads();
  await act(async () => { fireEvent.click(within(card("waiting")).getByRole("button", { name: "Approve the change" })); });
  expect(api.post).toHaveBeenCalledWith("/owner-portal/documents/waiting/amendment/2/decision", { accept: true, terms_hash: "h".repeat(64) });
  expect(reads()).toBe(before + 1);
});

test.each([
  ["waiting", () => within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" })],
  ["plain", () => card("plain")],
])("a notice's link to %s brings its card into view and moves focus there", async (id, target) => {
  window.history.pushState({}, "", `/owner-documents?document=${id}`);
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(target()).toHaveFocus();
  } finally {
    window.history.pushState({}, "", "/");
  }
});
